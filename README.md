# PLUMB · 机器人数据验收

> **不造数据，只定准绳。**
> *We don't make data. We make it verifiable.*

机器人采集数据（ego 头戴 / UMI 手持 / 遥操作）的**交付验收工具**。15 项检查，**零依赖，只用 Python 标准库**。

```bash
git clone <this-repo>
cd plumb
python plumb.py check examples/broken.egopack
```

跑完你会看到 9 个 FAIL——那是故意埋进去的。**先看它能不能抓出来，再决定要不要用它验你的数据。**

---

## 为什么需要它

采集商交付的包，"看起来能用"和"真的能用"之间，差了 15 项检查：

| 常见问题 | 后果 | PLUMB 抓得到 |
|---|---|---|
| `video.mp4` 只是 `cam0.mp4` 的副本 | 你以为有两路，其实一路 | ✅ 第 2/4 项 |
| 时间戳由 `frame_index/fps` 计算 | 帧间隔呈两档交替，与 IMU 对不上 | ✅ 第 5 项 |
| 30 fps 打包路径固定丢 20 帧 | 动作和画面错位 | ✅ 第 2/3 项 |
| `hand.jsonl` 是 0 字节 | 手部数据全丢 | ✅ 第 8 项 |
| 没有 `calib/` | 做不了任何 3D 应用 | ✅ 第 10 项 |
| `started_at` 与 `session_id` 日期不一致 | 设备 RTC 未同步 | ✅ 第 12 项 |

这些都不是"玄学质量问题"，是**可以自动判定的硬缺陷**。

---

## 15 项检查

| # | 检查 | 判什么 |
|---|---|---|
| 1 | 通道完整性 | cam0..cam3 是否齐全 |
| 2 | 四路帧数一致 | 帧数差 > 0 即 FAIL |
| 3 | 帧数 = 时间戳行数 | 一行一帧 |
| 4 | 四路时长一致 | 差 ≤ 1 帧，且各路 fps 一致 |
| 5 | 时间戳精度 | 拟合残差 ≤16 ms，且**帧间隔不得呈多峰**（量化特征） |
| 6 | 跨路首帧偏移 | ≤1 帧（软同步） |
| 7 | IMU / pose 采样率 | IMU ≥200 Hz |
| 8 | 手部数据 | 存在且非 0 字节（或声明 `hand_status:none`） |
| 9 | 深度 | 逐帧 16bit，帧数与视频一致 |
| 10 | 标定文件 | `calib/intrinsics.yaml` + `extrinsics.yaml` |
| 11 | 打包残留 | 无 `.packing` / `.tmp` |
| 12 | 元数据时间 | `started_at` 与 `session_id` 同日期 |
| 13 | manifest 校验 | SHA-256 逐文件比对 |
| 14 | 打包透明度 | 声明 `capture_fps` / `pack_fps` / `dropped_frames` |
| 15 | 通道声明一致 | `meta.streams` 与实际文件一致 |

详细说明见 [docs/checks.md](docs/checks.md)。

---

## 它抓过什么

在公开数据集上，与**官方人工判决**对账（SieloRobotics `rebot_machine_tending`，233 条 episode）：

| 项 | 结果 |
|---|---|
| 与官方算的跟踪误差对比 | 平均差 **0.000**，相关系数 **1.000** |
| 官方标记的 13 个坏样本 | **13/13 全部命中，0 漏** |
| 官方手工修复的 8 处标注异常 | **8/8 全部命中** |
| 误报（把好数据判成坏） | **0 条** |

在干净数据集上（`lerobot/pusht` 206 条、`lerobot/aloha_static_coffee` 50 条）：

**0 误报，全部 PASS。**

完整方法与复现步骤见 [docs/validation.md](docs/validation.md)。

---

## 边界（写清楚，是为了不被追问）

| 做不到 | 原因 |
|---|---|
| **不判"数据好不好"** | 同样 40 秒的重抓，想让策略学会重抓就留着，只想干净演示就删——这是业务判断 |
| **不做视觉判断** | 掉落零件、冻结黑帧要看画面，不在 15 项内 |
| **不检查动作层** | 跟踪误差、抖动、关节回绕、子任务切分属 **PLUMB-24** |
| **不替你定阈值** | 阈值随任务变，需按你的采集协议标定 |

---

## 用法

```bash
# 单个包
python plumb.py check path/to/xxx.egopack

# 多个包（会输出对比总表）
python plumb.py check pack1.egopack pack2.egopack pack3.egopack
```

退出码：`0` 全通过，`1` 有 FAIL，`2` 用法错误——**可以直接接进 CI**。

报告同时写入 `<包目录>/plumb_report.md`。

```yaml
# GitHub Actions 示例
- run: python plumb.py check data/*.egopack
```

---

## 数据包结构

```
<session_id>/
├── meta.json          # session_id / started_at / fps / channels / streams
├── manifest.json      # [{"path": "...", "sha256": "..."}] 或 "sha256  path" 行
├── calib/
│   ├── intrinsics.yaml
│   └── extrinsics.yaml
├── cam0.mp4 … cam3.mp4
├── cam0_ts.csv … cam3_ts.csv      # frame_index,time_ns
├── pose.csv                       # time_ns,tx,ty,tz,qx,qy,qz,qw
├── imu.csv                        # ≥200 Hz
├── hand.jsonl                     # 每帧 21 点 + 置信度
└── depth/                         # 逐帧 16bit
```

---

## 生成示例包

```bash
python examples/make_example.py
python plumb.py check examples/pass.egopack      # → PASS
python plumb.py check examples/broken.egopack    # → FAIL（9 项）
```

需要 `ffmpeg`（可用环境变量 `FFMPEG` 指定路径）。

---

## 关于 PLUMB-24

15 项覆盖**文件层面**的完整性。**动作层面**——跟踪误差、单帧动作步长、抖动、关节角回绕、最长静止、子任务切分、单步时长、中止检测——共 8 项，属 **PLUMB-24**。

原因不是藏私：动作层阈值必须按你的机器人、采样率、任务结构标定，通用默认值会误伤。

需要标定或完整报告，请开 Issue 或联系仓库作者。

---

## License

MIT —— 拿去用，随便改，商用也行。**15 项检查变成一个行业默认动作，比锁住它值钱。**
