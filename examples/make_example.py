#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
生成示例数据包（供 PLUMB 演示与回归测试）

    python examples/make_example.py

会生成:
    examples/pass.egopack    全部 15 项通过
    examples/broken.egopack  故意埋 8 处缺陷，用来验证工具真的能抓出来

只用标准库 + ffmpeg（若系统无 ffmpeg，可设 FFMPEG 环境变量）。
视频故意做得很小（160x120, 30 帧），保证仓库体积。
"""
import os
import sys
import json
import shutil
import subprocess
from datetime import datetime, timezone, timedelta

HERE = os.path.dirname(os.path.abspath(__file__))
FPS = 30
W, H = 160, 120
NS0 = 1765987200000000000          # 2026-12-17T12:00:00Z
SEQ = "S20261217120000AB12CD"
CAM_NAMES = ["front_left", "front_right", "back_left", "back_right"]


def find_ffmpeg():
    if os.environ.get("FFMPEG"):
        return os.environ["FFMPEG"]
    for c in ("ffmpeg", "/usr/bin/ffmpeg", "ffmpeg.exe"):
        p = shutil.which(c)
        if p:
            return p
    cand = r"D:\pylibs\imageio_ffmpeg\binaries"
    if os.path.isdir(cand):
        for f in sorted(os.listdir(cand)):
            if f.startswith("ffmpeg"):
                return os.path.join(cand, f)
    return None


def make_mp4(ff, path, nframes, pattern="testsrc2"):
    cmd = [ff, "-y", "-loglevel", "error",
           "-f", "lavfi", "-i", "%s=size=%dx%d:rate=%d" % (pattern, W, H, FPS),
           "-frames:v", str(nframes), "-c:v", "libx264", "-preset", "ultrafast",
           "-pix_fmt", "yuv420p", path]
    subprocess.run(cmd, check=True)


def ts_uniform(n, ns0=NS0):
    return [int(ns0 + i * 1e9 / FPS) for i in range(n)]


def ts_quantized(n, ns0=NS0, tick=11764706):      # 11.76ms 刻，2:3 交替
    out, t = [], ns0
    for i in range(n):
        out.append(int(t))
        t += tick * (2 if i % 5 in (0, 1) else 3)
    return out


def w(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)


def write_cam(d, i, nframes, ts, ff):
    make_mp4(ff, os.path.join(d, "cam%d.mp4" % i), nframes)
    rows = ["frame_index,time_ns"] + ["%d,%d" % (k, t) for k, t in enumerate(ts)]
    w(os.path.join(d, "cam%d_ts.csv" % i), "\n".join(rows) + "\n")


def write_meta(d, seq=SEQ, started="2026-12-17T12:00:00+08:00", chans=4, depth=True):
    meta = {
        "session_id": seq,
        "started_at": started,
        "device_sn": "SAMPLE-SN-0001",
        "fps": FPS,
        "channels": ["cam%d" % i for i in range(chans)],
        "channel_names": CAM_NAMES[:chans],
        "depth_available": depth,
        "hand_available": True,
        "sdk_version": "0.0.0-sample",
    }
    w(os.path.join(d, "meta.json"), json.dumps(meta, ensure_ascii=False, indent=2))


def write_pose_imu(d, n):
    pose = ["time_ns,tx,ty,tz,qx,qy,qz,qw"]
    for i, t in enumerate(ts_uniform(n)):
        pose.append("%d,%.4f,%.4f,%.4f,0.902800,-0.413200,-0.045700,-0.109800"
                    % (t, 0.001 * i, 0.0005 * i, 0.0))
    w(os.path.join(d, "pose.csv"), "\n".join(pose) + "\n")

    imu = ["time_ns,ax,ay,az,gx,gy,gz"]
    step = int(1e9 / 250)
    for i in range(int(n / FPS * 250)):
        imu.append("%d,0.01,-0.02,-9.79,0.10,0.05,0.02" % (NS0 + i * step))
    w(os.path.join(d, "imu.csv"), "\n".join(imu) + "\n")


def write_hand(d, n, empty=False):
    p = os.path.join(d, "hand.jsonl")
    if empty:
        w(p, "")
        return
    rows = []
    for i, t in enumerate(ts_uniform(n)):
        lm = [[0.001 * (j % 7), 0.002 * (j % 5), 0.3, 0.98] for j in range(21)]
        rows.append(json.dumps({"time_ns": t, "frame_index": i,
                                "left": lm, "right": lm}, ensure_ascii=False))
    w(p, "\n".join(rows) + "\n")


def write_calib(d):
    """写 calib/intrinsics.yaml + extrinsics.yaml（验收要求的两个文件名）"""
    lines = ["# sample calibration", "cameras:"]
    for i, nm in enumerate(CAM_NAMES):
        lines += [
            "  cam%d:" % i,
            "    name: %s" % nm,
            "    fx: 96.0",
            "    fy: 96.0",
            "    cx: 80.0",
            "    cy: 60.0",
            "    width: %d" % W,
            "    height: %d" % H,
            "    distortion: [0.0, 0.0, 0.0, 0.0, 0.0]",
        ]
    w(os.path.join(d, "calib", "intrinsics.yaml"), "\n".join(lines) + "\n")

    lines = ["# sample extrinsics, reference cam0", "reference_camera: cam0", "cameras:"]
    for i in range(len(CAM_NAMES)):
        lines += [
            "  cam%d:" % i,
            "    R: [1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0]",
            "    t: [%.3f, 0.0, 0.0]" % (0.06 * i),
        ]
    w(os.path.join(d, "calib", "extrinsics.yaml"), "\n".join(lines) + "\n")


def write_depth(d, n):
    """逐帧深度占位：验收按 depth/ 里的文件数比对视频帧数"""
    dd = os.path.join(d, "depth")
    os.makedirs(dd, exist_ok=True)
    for i in range(n):
        p = os.path.join(dd, "%06d.depth" % i)
        with open(p, "wb") as f:
            f.write(b"PLUMB-DEPTH16 %dx%d frame=%d" % (W, H, i))
            f.write(b"\x00" * 64)


def write_manifest(d):
    import hashlib
    lines = []
    for root, _, files in os.walk(d):
        for fn in sorted(files):
            if fn in ("manifest.json", ".packing"):
                continue
            p = os.path.join(root, fn)
            rel = os.path.relpath(p, d).replace("\\", "/")
            h = hashlib.sha256(open(p, "rb").read()).hexdigest()
            lines.append("%s  %s" % (h, rel))
    w(os.path.join(d, "manifest.json"),
      json.dumps({"algorithm": "sha256", "files": lines}, indent=2))


def build_pass(ff):
    d = os.path.join(HERE, "pass.egopack")
    shutil.rmtree(d, ignore_errors=True)
    os.makedirs(d)
    n = 30
    for i in range(4):
        write_cam(d, i, n, ts_uniform(n), ff)
    write_meta(d)
    write_pose_imu(d, n)
    write_hand(d, n)
    write_calib(d)
    write_depth(d, n)
    write_manifest(d)
    return d


def build_broken(ff):
    d = os.path.join(HERE, "broken.egopack")
    shutil.rmtree(d, ignore_errors=True)
    os.makedirs(d)
    n = 30
    # 缺陷 1: cam0 少 5 帧（帧数不一致 / 时长不一致 / 帧数≠时间戳行数）
    write_cam(d, 0, n - 5, ts_uniform(n), ff)      # 时间戳仍是 30 行
    for i in (1, 2, 3):
        # 缺陷 2: 时间戳两档交替（量化）
        write_cam(d, i, n, ts_quantized(n), ff)
    # 缺陷 3: 元数据日期与 session_id 不一致（RTC 未同步）
    write_meta(d, started="2026-06-21T09:14:00+08:00")
    write_pose_imu(d, n)
    # 缺陷 4: hand.jsonl 空文件
    write_hand(d, n, empty=True)
    # 缺陷 5: 没有 calib/ 目录
    # 缺陷 6: 只有 depth.jpg，没有 depth/ 目录
    w(os.path.join(d, "depth.jpg"), "not-a-real-jpeg")
    # 缺陷 7: 打包残留
    w(os.path.join(d, ".packing"), "tmp")
    # 缺陷 8: 没有 manifest.json
    return d


def main():
    ff = find_ffmpeg()
    if not ff:
        print("找不到 ffmpeg。可设置环境变量 FFMPEG=<路径>")
        return 2
    print("ffmpeg:", ff)
    a = build_pass(ff)
    print("生成", a)
    b = build_broken(ff)
    print("生成", b)
    return 0


if __name__ == "__main__":
    sys.exit(main())
