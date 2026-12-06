#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
PLUMB · 机器人数据验收（准绳）
Robot data acceptance checker - 15 checks, zero dependencies.

不造数据，只定准绳。 / We don't make data. We make it verifiable.

用法 / Usage:
    python plumb.py check <数据包目录> [<目录> ...]
    python plumb.py check examples/broken.egopack

输出 / Output:
    每个样本打印报告并写入 <目录>/plumb_report.md
    exit code 1 if any FAIL

依赖 / Dependencies: 仅 Python 标准库 / standard library only
"""

import os
import sys
import json
import struct
import hashlib
import statistics as st
from datetime import datetime

FAIL, WARN, INFO, SKIP = "FAIL", "WARN", "INFO", "SKIP"


# ---------------------------------------------------------------- MP4 解析

def _find_box(f, start, end, name):
    pos = start
    while pos < end - 8:
        f.seek(pos)
        hdr = f.read(8)
        if len(hdr) < 8:
            return None
        size, typ = struct.unpack(">I4s", hdr)
        typ = typ.decode("latin1")
        hl = 8
        if size == 1:
            size = struct.unpack(">Q", f.read(8))[0]
            hl = 16
        elif size == 0:
            size = end - pos
        if size < hl:
            return None
        if typ == name:
            return (pos + hl, size - hl)
        pos += size
    return None


def mp4_info(path):
    """返回 width/height/frames/duration/stts_deltas/timescale"""
    info = dict(width=0, height=0, frames=0, duration=0.0, deltas=[], timescale=0)
    total = os.path.getsize(path)
    with open(path, "rb") as f:
        mo = _find_box(f, 0, total, "moov")
        if not mo:
            return None
        mv = _find_box(f, mo[0], mo[0] + mo[1], "mvhd")
        if mv:
            f.seek(mv[0])
            ver = f.read(1)[0]
            f.read(3)
            if ver == 0:
                f.read(8)
                ts, dur = struct.unpack(">II", f.read(8))
            else:
                f.read(16)
                ts, dur = struct.unpack(">IQ", f.read(12))
            info["timescale"] = ts
            info["duration"] = dur / ts if ts else 0.0
        tk = _find_box(f, mo[0], mo[0] + mo[1], "trak")
        if tk:
            th = _find_box(f, tk[0], tk[0] + tk[1], "tkhd")
            if th:
                f.seek(th[0])
                ver = f.read(1)[0]
                f.seek(th[0] + (76 if ver == 0 else 88))
                w, h = struct.unpack(">II", f.read(8))
                info["width"], info["height"] = w // 65536, h // 65536
            md = _find_box(f, tk[0], tk[0] + tk[1], "mdia")
            mn = _find_box(f, md[0], md[0] + md[1], "minf") if md else None
            sb = _find_box(f, mn[0], mn[0] + mn[1], "stbl") if mn else None
            if sb:
                sz = _find_box(f, sb[0], sb[0] + sb[1], "stsz")
                if sz:
                    f.seek(sz[0] + 4)
                    _, cnt = struct.unpack(">II", f.read(8))
                    info["frames"] = cnt
                stt = _find_box(f, sb[0], sb[0] + sb[1], "stts")
                if stt:
                    f.seek(stt[0] + 4)
                    n = struct.unpack(">I", f.read(4))[0]
                    for _ in range(min(n, 4096)):
                        c, dl = struct.unpack(">II", f.read(8))
                        info["deltas"].append((c, dl))
    return info


# ---------------------------------------------------------------- 工具

def load_meta(d):
    p = os.path.join(d, "meta.json")
    if not os.path.exists(p):
        return None
    raw = open(p, "rb").read()
    if raw.startswith(b"\xef\xbb\xbf"):
        raw = raw[3:]          # 去 UTF-8 BOM
    for enc in ("utf-8", "gbk", "latin1"):
        try:
            return json.loads(raw.decode(enc))
        except Exception:
            continue
    return None


def read_csv_col(path, col, has_header=True):
    if not os.path.exists(path):
        return []
    lines = open(path, encoding="utf-8", errors="replace").read().splitlines()
    body = lines[1:] if has_header else lines
    out = []
    for ln in body:
        if not ln.strip():
            continue
        parts = ln.split(",")
        try:
            out.append(int(float(parts[col])))
        except Exception:
            pass
    return out


def linfit(vals):
    """返回 (每帧毫秒, 等效fps, 最大残差毫秒(有符号: 正=滞后))"""
    n = len(vals)
    if n < 3:
        return None, None, None
    xs = list(range(n))
    mx = sum(xs) / n
    my = sum(vals) / n
    den = sum((x - mx) ** 2 for x in xs)
    if den == 0:
        return None, None, None
    b = sum((x - mx) * (y - my) for x, y in zip(xs, vals)) / den
    a = my - b * mx
    resid = [y - (a + b * x) for x, y in zip(xs, vals)]
    return b / 1e6, (1e9 / b if b else None), max(abs(r) for r in resid) / 1e6


def period_grid(v, lo=5.0, hi=45.0, step=0.02, tol=0.5):
    """估计时间戳的基本节拍（ms）与该节拍对应的等效频率（Hz）

    取「平均残差 < tol 的最大周期」，避免落到 1/2、1/3 次谐波上。
    """
    dts = [(b - a) / 1e6 for a, b in zip(v, v[1:])]
    if len(dts) < 10:
        return None, None, None
    cands = []
    p = lo
    while p <= hi + 1e-9:
        c = 0.0
        for d in dts:
            m = max(1, int(round(d / p)))
            c += abs(d - m * p)
        cands.append((p, c / len(dts)))
        p += step
    ok = [(p, r) for p, r in cands if r < tol]
    if not ok:
        p, r = min(cands, key=lambda x: x[1])
        return p, (1000.0 / p if p else None), r
    p, r = max(ok, key=lambda x: x[0])
    return p, 1000.0 / p, r


def sha256(path, buf=1 << 20):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for blk in iter(lambda: f.read(buf), b""):
            h.update(blk)
    return h.hexdigest()


def parse_session_time(sid):
    """S + YYYYMMDD + HHMMSS + 4位 → datetime"""
    try:
        s = sid.lstrip("S")
        if len(s) < 14 or not s[:14].isdigit():
            return None
        return datetime.strptime(s[:14], "%Y%m%d%H%M%S")
    except Exception:
        return None


# ---------------------------------------------------------------- 检查器

class Report:
    def __init__(self, path):
        self.path = path
        self.name = os.path.basename(path.rstrip("\\/"))
        self.rows = []

    def add(self, no, level, title, detail):
        self.rows.append(dict(no=no, level=level, title=title, detail=detail))

    @property
    def fails(self):
        return [r for r in self.rows if r["level"] == FAIL]

    @property
    def warns(self):
        return [r for r in self.rows if r["level"] == WARN]

    @property
    def passed(self):
        return not self.fails


def check(d):
    rep = Report(d)
    meta = load_meta(d) or {}

    # -- 采集基本量 -------------------------------------------------
    cams, infos = [], {}
    for i in range(8):
        p = os.path.join(d, "cam%d.mp4" % i)
        if os.path.exists(p):
            cams.append(i)
            infos[i] = mp4_info(p) or {}

    # 1 通道完整性
    if len(cams) < 4:
        rep.add(1, FAIL, "通道完整性",
                "仅找到 %d 路视频 (%s)，规范要求 cam0..cam3 四路齐全"
                % (len(cams), ",".join("cam%d" % i for i in cams) or "无"))
    else:
        rep.add(1, INFO, "通道完整性", "cam0..cam3 齐全 (%d 路)" % len(cams))

    # 2 帧数一致
    frames = [infos[i].get("frames", 0) for i in cams] if cams else []
    if len(frames) >= 2:
        if len(set(frames)) == 1:
            rep.add(2, INFO, "四路帧数一致", "均为 %d 帧" % frames[0])
        else:
            rep.add(2, FAIL, "四路帧数一致",
                    "帧数不一致 %s（最大差 %d 帧 = %.2f s）"
                    % (frames, max(frames) - min(frames),
                       (max(frames) - min(frames)) / 30.0))
    elif cams:
        rep.add(2, WARN, "四路帧数一致", "只有 1 路，无法比较")

    # 3 帧数 == 时间戳行数
    ts_map = {}
    for i in cams:
        ts_map[i] = read_csv_col(os.path.join(d, "cam%d_ts.csv" % i), 1)
    bad = []
    for i in cams:
        nf = infos[i].get("frames", 0)
        nt = len(ts_map[i])
        if nt == 0:
            bad.append("cam%d 无时间戳表" % i)
        elif nt != nf:
            bad.append("cam%d 视频 %d 帧 / 时间戳 %d 行（差 %d）" % (i, nf, nt, nt - nf))
    if bad:
        rep.add(3, FAIL, "帧数=时间戳行数", "；".join(bad))
    else:
        rep.add(3, INFO, "帧数=时间戳行数", "逐路一致")

    # 4 时长一致（≤ 1 帧）
    durs = [infos[i].get("duration", 0.0) for i in cams] if cams else []
    if len(durs) >= 2:
        if min(durs) <= 0:
            rep.add(4, FAIL, "四路时长一致",
                    "无法读取容器时长（mvhd 缺失或损坏）: %s" % durs)
        else:
            spread = max(durs) - min(durs)
            fps_each = [infos[i]["frames"] / infos[i]["duration"]
                        for i in cams if infos[i].get("duration")]
            fps_spread = (max(fps_each) - min(fps_each)) if fps_each else 0
            if spread <= 1.0 / 30 + 1e-6 and fps_spread <= 1.0:
                rep.add(4, INFO, "四路时长一致", "差 %.3f s，各路 %.2f–%.2f fps"
                        % (spread, min(fps_each), max(fps_each)))
            elif spread <= 1.0 / 30 + 1e-6:
                rep.add(4, FAIL, "四路时长一致",
                        "时长相同但各路帧率不同（%.2f–%.2f fps），说明各路编码参数不一致"
                        % (min(fps_each), max(fps_each)))
            else:
                rep.add(4, FAIL, "四路时长一致",
                        "时长差 %.3f s（上限 0.033 s）: %s"
                        % (spread, ["%.3f" % x for x in durs]))

    # 5 前置：逐路扫描间隔分布，任一路呈多峰即视为量化/重采样
    quant_cams = []
    for _c in cams:
        _v = ts_map.get(_c) or []
        if len(_v) < 8:
            continue
        _dts = [round((b - a) / 1e6, 1) for a, b in zip(_v, _v[1:])]
        from collections import Counter as _C
        _cnt = _C(_dts)
        _tot = sum(_cnt.values())
        _pk = sorted(k for k, n in _cnt.items() if n / _tot > 0.05)
        if len(_pk) >= 2 and (_pk[1] - _pk[0]) >= 1.0:
            quant_cams.append((_c, _pk[:3]))

    # 5 时间戳拟合（量化/重采样检测）
    if any(ts_map[i] for i in cams):
        i0 = next(i for i in cams if ts_map[i])
        v = ts_map[i0]
        per, fps, resid = linfit(v)
        if fps:
            # 检测重采样双峰
            dts = [round((b - a) / 1e6, 1) for a, b in zip(v, v[1:])]
            from collections import Counter
            cnt = Counter(dts)
            total = sum(cnt.values())
            peaks = [(k, n) for k, n in cnt.most_common() if n / total > 0.05]
            note = "cam%d 拟合 %.2f fps，最大残差 %.2f ms" % (i0, fps, resid)
            bimodal = False
            if len(peaks) >= 2:
                vals = sorted(k for k, _ in peaks[:2])
                step = vals[1] - vals[0]
                if step >= 1.0:
                    bimodal = True
                note += ("；间隔呈多峰 %s，峰差 %.1f ms（相当于 %.1f Hz 的时间刻），"
                         "说明时间戳经过重采样/量化，而非逐帧采集时刻"
                         % (["%.1fms×%d" % (k, n) for k, n in peaks], step, 1000.0 / step))
            if resid > 16.0:
                rep.add(5, FAIL, "时间戳精度", note + "（上限 16 ms）")
            elif bimodal or quant_cams:
                rep.add(5, FAIL, "时间戳精度",
                        note + ("；量化路: %s" % ", ".join("cam%d %s" % (c, p) for c, p in quant_cams) if quant_cams else "")
                        + "（帧间隔呈两档以上，属量化/重采样，不符合逐帧采集要求）")
            else:
                rep.add(5, INFO, "时间戳精度", note)

            # 5b 不同路之间首帧偏移
            firsts = {i: ts_map[i][0] for i in cams if ts_map[i]}
            if len(firsts) >= 2:
                base = min(firsts.values())
                offs = {i: (t - base) / 1e6 for i, t in firsts.items()}
                mx = max(abs(x) for x in offs.values())
                lvl = INFO if mx <= 16 else WARN
                rep.add(6, lvl, "跨路首帧偏移",
                        "相对最早一路: %s（最大 %.1f ms）"
                        % (", ".join("cam%d %+.1fms" % (k, v) for k, v in sorted(offs.items())), mx))
            else:
                rep.add(6, SKIP, "跨路首帧偏移", "跳过：可用时间戳不足 2 路")
    else:
        rep.add(5, SKIP, "时间戳精度", "跳过：无 camN_ts.csv")
        rep.add(6, SKIP, "跨路首帧偏移", "跳过：无 camN_ts.csv")

    # 7 IMU / pose 采样率
    imu = read_csv_col(os.path.join(d, "imu.csv"), 0)
    pose = read_csv_col(os.path.join(d, "pose.csv"), 0)
    if len(imu) < 3:
        rep.add(7, FAIL, "IMU / pose", "imu.csv 缺失或样本不足（pose.csv %d 条）" % len(pose))
    elif len(pose) < 3:
        rep.add(7, FAIL, "IMU / pose", "pose.csv 缺失或样本不足（imu.csv %d 条）" % len(imu))
    else:
        _, hz, _ = linfit(imu)
        if hz is None:
            rep.add(7, FAIL, "IMU / pose", "无法解析时间列")
        else:
            extra = "；pose %d 条" % len(pose)
            if hz < 100:
                rep.add(7, FAIL, "IMU / pose 采样率",
                        "IMU %.1f Hz（规范 ≥200 Hz，下限 100 Hz）%s" % (hz, extra))
            elif hz < 200:
                rep.add(7, WARN, "IMU / pose 采样率",
                        "IMU %.1f Hz（规范要求 ≥200 Hz）%s" % (hz, extra))
            else:
                rep.add(7, INFO, "IMU / pose 采样率", "IMU %.1f Hz%s" % (hz, extra))

    # 8 手部
    hp = os.path.join(d, "hand.jsonl")
    hstat = meta.get("hand_status")
    if not os.path.exists(hp):
        rep.add(8, FAIL, "手部数据", "缺少 hand.jsonl（无手时也必须给空 valid 行 + hand_status:none）")
    else:
        size = os.path.getsize(hp)
        if size == 0:
            if hstat == "none":
                rep.add(8, WARN, "手部数据", "0 字节，但 meta.hand_status=none（按规范应给 valid:false 行）")
            else:
                rep.add(8, FAIL, "手部数据", "0 字节且未声明 hand_status")
        else:
            rep.add(8, INFO, "手部数据", "%.1f KB" % (size / 1024.0))

    # 9 深度
    dep_dir = os.path.join(d, "depth")
    if os.path.isdir(dep_dir):
        n = len([x for x in os.listdir(dep_dir) if not x.startswith(".")])
        expect = infos[cams[0]]["frames"] if cams else 0
        if n == 0:
            rep.add(9, FAIL, "深度", "depth/ 目录为空")
        elif expect and abs(n - expect) > 2:
            rep.add(9, FAIL, "深度", "depth/ 有 %d 帧，视频 %d 帧，数量不匹配" % (n, expect))
        else:
            rep.add(9, INFO, "深度", "%d 帧" % n)
    elif os.path.exists(os.path.join(d, "depth.jpg")):
        rep.add(9, FAIL, "深度", "只有 depth.jpg 预览图，非逐帧 16bit 深度流")
    else:
        rep.add(9, FAIL, "深度", "无深度数据")

    # 10 标定
    cal = os.path.join(d, "calib")
    ok = all(os.path.exists(os.path.join(cal, n)) and os.path.getsize(os.path.join(cal, n)) > 0
             for n in ("intrinsics.yaml", "extrinsics.yaml")) if os.path.isdir(cal) else False
    if ok:
        rep.add(10, INFO, "标定文件", "calib/intrinsics.yaml + extrinsics.yaml")
    else:
        rep.add(10, FAIL, "标定文件", "缺少 calib/intrinsics.yaml 或 extrinsics.yaml（无标定不可作为可交付数据）")

    # 11 打包残留 / 零字节
    junk = []
    if os.path.exists(os.path.join(d, ".packing")):
        junk.append(".packing 残留")
    zeros = []
    for n in os.listdir(d):
        p = os.path.join(d, n)
        if os.path.isfile(p) and os.path.getsize(p) == 0:
            zeros.append(n)
    if junk:
        rep.add(11, WARN, "打包残留", "；".join(junk) + "（不影响数据可用性，但说明打包未收尾）")
    elif zeros:
        rep.add(11, WARN, "零字节文件", ", ".join(zeros))
    else:
        rep.add(11, INFO, "打包残留", "无 .packing，无零字节文件")

    # 12 元数据时间自洽
    sid = meta.get("session_id") or os.path.basename(d).split(".")[0]
    dt_sid = parse_session_time(sid)
    started = meta.get("started_at")
    if dt_sid and started:
        try:
            dt_st = datetime.strptime(started[:19], "%Y-%m-%dT%H:%M:%S")
            delta = abs((dt_st - dt_sid).total_seconds())
            if delta <= 300:
                rep.add(12, INFO, "元数据时间", "started_at 与 session_id 一致（差 %.0f s）" % delta)
            else:
                rep.add(12, FAIL, "元数据时间",
                        "started_at=%s 与 session_id(%s) 相差 %.1f 小时，设备 RTC 未同步"
                        % (started, dt_sid.strftime("%Y-%m-%d %H:%M"), delta / 3600.0))
        except Exception:
            rep.add(12, WARN, "元数据时间", "started_at 格式无法解析: %r" % started)
    else:
        rep.add(12, WARN, "元数据时间", "缺少 session_id 或 started_at")

    # 13 manifest + 哈希
    mp = os.path.join(d, "manifest.json")
    if not os.path.exists(mp):
        rep.add(13, FAIL, "manifest 清单", "缺少 manifest.json（无法校验文件完整性）")
    else:
        try:
            man = json.loads(open(mp, encoding="utf-8").read())
            entries = man if isinstance(man, list) else man.get("files", [])
            mism = checked = 0
            for e in entries:
                rel = want = None
                if isinstance(e, dict):
                    rel, want = e.get("path"), e.get("sha256")
                elif isinstance(e, str) and e.strip():
                    parts = e.strip().split(None, 1)
                    if len(parts) == 2 and len(parts[0]) >= 16:
                        want, rel = parts[0], parts[1].strip()
                if not rel or not want:
                    continue
                fp = os.path.join(d, rel)
                if not os.path.exists(fp):
                    mism += 1
                    continue
                checked += 1
                if sha256(fp)[: len(want)] != want[: len(want)]:
                    mism += 1
            rep.add(13, INFO if mism == 0 else FAIL, "manifest 校验",
                    "校验 %d 个文件，不一致 %d" % (checked, mism) if checked else "manifest 无有效条目")
        except Exception as e:
            rep.add(13, FAIL, "manifest 校验", "解析失败: %s" % e)

    # 14 打包透明度
    cap = meta.get("capture_fps")
    pk = meta.get("pack_fps")
    drop = meta.get("dropped_frames")
    if cap and pk:
        rep.add(14, INFO, "打包透明度", "capture_fps=%s, pack_fps=%s, dropped=%s" % (cap, pk, drop))
    else:
        rep.add(14, WARN, "打包透明度",
                "meta 未声明 capture_fps / pack_fps / dropped_frames（重采样与丢帧不可追溯）")

    # 15 通道与 meta.streams 一致
    declared = meta.get("streams")
    if isinstance(declared, list) and declared:
        cnt = sum(1 for s in declared if str(s.get("name", "")).startswith("cam"))
        miss = set("cam%d" % i for i in range(cnt)) - set("cam%d" % i for i in cams)
        rep.add(15, INFO if cnt == len(cams) else WARN, "通道声明一致",
                "meta 声明 %d 路相机，实际 %d 路%s"
                % (cnt, len(cams), ("，缺 %s" % ",".join(sorted(miss))) if miss else ""))
    else:
        rep.add(15, WARN, "通道声明一致", "meta 未声明 streams，无法比对")
    return rep


# ---------------------------------------------------------------- 输出

LEVEL_ICON = {FAIL: "[FAIL]", WARN: "[WARN]", INFO: "[ OK ]", SKIP: "[SKIP]"}


def render(rep):
    out = []
    out.append("=" * 78)
    out.append("PLUMB 数据验收报告  ·  %s" % rep.name)
    out.append("=" * 78)
    for r in rep.rows:
        out.append("%s %2d. %s" % (LEVEL_ICON[r["level"]], r["no"], r["title"]))
        for line in str(r["detail"]).split("；"):
            out.append("        %s" % line)
    out.append("-" * 78)
    verdict = "PASS" if rep.passed else "FAIL"
    out.append("结果: %s   (%d FAIL / %d WARN / %d 项检查)"
               % (verdict, len(rep.fails), len(rep.warns), len(rep.rows)))
    out.append("")
    return "\n".join(out)


def main():
    argv = sys.argv[1:]
    if not argv:
        print(__doc__)
        return 2
    if argv[0] == "check":
        argv = argv[1:]
    dirs = [a for a in argv if os.path.isdir(a)]
    if not dirs:
        print("未找到有效目录 / no valid directory")
        return 2

    reps = []
    for d in dirs:
        rep = check(d)
        reps.append(rep)
        text = render(rep)
        print(text)
        try:
            with open(os.path.join(d, "plumb_report.md"), "w", encoding="utf-8") as f:
                f.write(text)
        except Exception:
            pass

    if len(reps) > 1:
        print("=" * 78)
        print("总表")
        print("=" * 78)
        print("%-42s %6s %6s %6s %s" % ("样本", "FAIL", "WARN", "结果", "主要问题"))
        for rep in reps:
            first = rep.fails[0]["title"] if rep.fails else "-"
            print("%-42s %6d %6d %6s %s" % (rep.name[:42], len(rep.fails), len(rep.warns),
                                            "PASS" if rep.passed else "FAIL", first))
    return 0 if all(r.passed for r in reps) else 1


if __name__ == "__main__":
    sys.exit(main())
