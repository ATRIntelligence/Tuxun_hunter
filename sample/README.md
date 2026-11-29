# 样本验证说明

本目录用于放置 **Burp 导出的脱敏流量样本**，配合 `tests/sample_validation.py`
验证坐标提取与轮次判定语义。

## 使用方法

1. 在 Burp 中选中相关请求 → 右键 → **Save items**（XML 格式导出）；
2. 将导出文件放到本目录（如 `burp_export.xml`）；
3. 运行：

```powershell
.venv\Scripts\python.exe tests\sample_validation.py sample\burp_export.xml
```

脚本会解码响应体、提取坐标候选、走一遍宽松模式裁决链，
并校验首个 pano 候选与预期答案坐标（脚本内 `EXPECTED` 常量）的一致性。

## 隐私提示

- Burp 导出包含完整请求/响应（含 base64 编码的认证头），**公开分享前请脱敏**；
- 扩展本身已对认证信息脱敏，但手动导出的样本不受扩展处理，需自行检查；
- 样本文件默认被 `.gitignore` 忽略，不会进入版本库。
