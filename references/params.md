# `perforated-street-stamp` 参数与配置说明

本文件规定 `scripts/render.py` 接受的完整 JSON 参数、双色 Risograph 映射默认值、错误码与随包资产清单。

## 1. JSON 字段规范

| 字段 | 类型 | 必填 | 默认值 | 说明 |
| :--- | :--- | :--- | :--- | :--- |
| `photos` | `string[]` | 是 | — | 1 张街景/建筑照片的工作区相对路径（亦兼容 `photo` 字符串）。 |
| `text` | `string[]` | 否 | `["BERLIN", "FRIEDRICHSHAIN"]` | 邮票顶部左上、右上两处地名标签；默认纯英文（拉丁字母自动转大写，仅用户明确要求时支持中文兜底）。 |
| `focus` | `number[]` | 否 | `[0.50, 0.50]` | 全幅底图 cover 裁切焦点 `[fx, fy]`（0～1）。 |
| `stamp_rect` | `number[]` | 否 | `[168, 279, 382, 648]` | 邮票外框 `[x, y, w, h]`（按 720×1280 基准等比缩放；若四值均在 `0..1` 则按画布比例解析；亦兼容 `stampRect`）。 |
| `ink` | `object` | 否 | `{"dark":"#1c462c","light":"#dae156"}` | 双色油墨：暗部深森林绿、亮部酸黄绿（亦支持顶层 `dark_ink` / `light_ink`）。 |
| `paper` | `string` | 否 | `"#d7cdb6"` | 邮票齿边米色纸底色。 |
| `pitch` | `number` | 否 | `18.5` | 齿孔参考节距（脚本按整孔数回算，保证四角齿形相位完全对称）。 |
| `hole_radius` | `number` | 否 | `5.5` | 半圆打孔半径（720 宽基准，按画布比例缩放；亦兼容 `holeRadius`）。 |
| `grain_seed` | `integer` | 否 | `91846` | Risograph 颗粒随机种子（亦兼容 `grainSeed` / `seed`）。 |
| `threshold_percentile` | `number` | 否 | `58.0` | 自适应亮度分位基准（自动钳位到 `[74, 185]`）。 |
| `width` / `height` | `integer` | 否 | `720` / `1280` | 输出 PNG 尺寸（9:16 竖版）。 |
| `output_name` | `string` | 否 | `"perforated_street_stamp.png"` | 输出目录内的 PNG 文件名。 |

## 2. 双色重映射与像素完整性说明

- **同源配准**：全幅原彩底图仅裁切缩放一次，邮票内部画面从同一像素数组切片，保证线条跨边完全连续。
- **双尺度局部对比度**：按 `0.24R + 0.62G + 0.14B` 计算亮度，结合半径 `26` 与半径 `4` 的积分图局部均值及确定性颗粒噪声映射至深绿/酸黄绿两色油墨。
- **纯净打孔**：外投影严格限定在纸边外侧且在半圆打孔内部置零，确保每个齿孔中心及远端背景与原图逐像素一致。

## 3. CLI 调用与 stdout 返回

```text
python3 '<包路径>/scripts/render.py' --out '<输出目录>' --config-json '{"photos":["input/street.jpg"],"text":["BERLIN","FRIEDRICHSHAIN"]}'
```

同时支持 `--config <path>`（或 `--config -`）。成功时 `stdout` 输出单行 JSON：

```json
{
  "status": "success",
  "artifact": {"relative_path": "out/perforated_street_stamp.png", "format": "png", "width": 720, "height": 1280},
  "checks": {"glyph_coverage": "ok", "external_network_urls": 0},
  "visual_review": "not_performed"
}
```

## 4. 常见错误码与内置字体许可

- `INVALID_CONFIG_JSON` / `MISSING_PHOTO` / `PHOTO_NOT_FOUND` / `PHOTO_DECODE_ERROR`：核对 JSON 语法及照片相对路径后最多修正重跑 1 次。
- 内置字体 `assets/fonts/JetBrainsMono-Bold.ttf`、`assets/fonts/Inter-ExtraBold.ttf`、`assets/fonts/NotoSansSC-Bold.ttf`（仅在用户明确指定中文文案时的字形兜底）均采用 SIL Open Font License 1.1（完整协议见 `assets/fonts/OFL.txt`）。
