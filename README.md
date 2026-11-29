# Tuxun Geo Monitor

Tuxun 图寻目标坐标监视系统：自动监视游戏流量，动态发现接口、识别每轮正确答案坐标，
并实时标注到 OpenStreetMap 地图。

**Burp Proxy → Montoya 扩展(脱敏) → Python 后端 → WebSocket → 前端 → 地图**

## 功能

- 🔍 **动态接口发现**：不写死任何游戏 API，自动积累接口知识库（SQLite）；
- 📍 **坐标智能识别**：街景 pano 元数据、键值对、GeoJSON、数组形式全覆盖，
  TARGET / PLAYER / GUESS / UNKNOWN 角色分类；
- 🎯 **轮次判定**：游戏生命周期信号（开局/提交/下一题）+ 跨球跳变 + 锚点距离
  三重证据驱动，坐标去重防重复标注；
- 🗺️ **实时地图**：答题完成自动飞到目标位置，瓦片源自动回退（OSM→Bing→高德）；
- 🔒 **本地安全**：仅监听 127.0.0.1，token 鉴权，认证信息双重脱敏不落库；
- 📜 **完整日志/历史**：Verbose/Compact 双模式、localStorage 持久化、JSON 导出。

## 快速开始（新电脑）

完整步骤见 **[docs/安装指南.md](docs/安装指南.md)**，摘要：

```powershell
python -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements.txt
.venv\Scripts\python.exe backend\main.py
# 浏览器打开 http://127.0.0.1:8765
# 把 backend\config.json 里的 token 填入 burp-extension\dist\tuxun-monitor.json（参照 .example.json）
# Burp 加载 burp-extension\dist\tuxun-monitor-extension.jar
```

## 目录结构

```
tuxun-geo-monitor/
├── frontend/tuxun_geo_monitor.html   # 前端（Leaflet + WebSocket）
├── backend/                          # FastAPI 后端（事件管线/知识库/轮次判定）
├── burp-extension/                   # Montoya API 扩展（源码 + 构建脚本 + 预编译 JAR）
├── tests/                            # 集成测试 / 启发式回归 / 样本验证 / 诊断工具
├── sample/                           # 脱敏流量样本（放自己的 Burp 导出）
├── docs/                             # 安装指南 / 测试报告 / 未完成事项 / 发布指南
├── config.example.json               # 后端配置示例（真实 config.json 首启自动生成）
└── requirements.txt
```

## 事件协议（后端 → 前端 WebSocket）

| type | 说明 | 关键字段 |
|---|---|---|
| `connection_status` | 连接状态（5 秒心跳） | `burp`, `browser`, `timestamp` |
| `log` | 日志事件 | `level`, `message`, `verbose_only` |
| `api_discovered` | 新接口发现 | `method`, `path` |
| `target_candidate` | 坐标候选（未验证，不上图） | `latitude`, `longitude`, `role`, `field_path`, `source` |
| `round_completed` | 答题完成 | `round_id`, `target`, `source`, `confidence` |
| `game_state` | 页面状态 | `state`: PRE_GAME / IN_ROUND / RESULT |

`confidence`：`verified`（页面状态+网络双重证据）/ `network_only`（仅强网络证据，橙色未验证样式上图）。

## 判定规则（证据驱动）

- **街景 pano 答案判定**：`[null,null,lat,lng]` 位置数组中，处于游戏上下文
  （见过 `game/join`/`game/guess`/`challenge/next` 等边界信号）且 ① 刚发生轮次边界
  或 ② 距本轮锚点超过 `pano_new_round_distance_m`（默认 500m）的 pano 判为答案坐标；
  锚点内小位移 = 街景移动不标注；落子回显（GUESS）不参与锚点；坐标去重保证每处答案只标一次。
- **答题完成**：严格模式需页面状态 `IN_ROUND→RESULT` + 回溯窗口内 TARGET 网络证据关联；
  证据不足进入待确认状态，**绝不伪造 TARGET**。

## 测试

```powershell
.venv\Scripts\python.exe tests\integration_test.py        # 集成测试（13 项）
.venv\Scripts\python.exe tests\test_round_heuristics.py   # 轮次启发式回归（8 项）
.venv\Scripts\python.exe tests\sample_validation.py sample\burp_export.xml   # 真实样本验证
```

测试报告见 [docs/测试报告.md](docs/测试报告.md)；未完成事项见 [docs/未完成事项.md](docs/未完成事项.md)。

## 免责声明

本项目仅供技术研究与学习交流使用。下载、使用或传播本项目，即视为已阅读并同意以下全部条款：

1. **仅供技术研究与学习**：本项目的开发目的是 Web 流量分析、接口逆向、数据可视化等
   安全研究技术的学习与探索，不面向任何实际使用场景。
2. **严禁用于破坏公平性**：严禁在任何在线游戏、比赛、竞技活动或日常游玩中使用本项目
   获取不正当优势、破坏游戏公平性或干扰他人正常体验。任何违规使用行为与本项目开发者无关。
3. **使用者自行承担风险**：因使用本项目产生的一切后果（包括但不限于账号封禁、
   服务条款争议、数据损失、法律纠纷等）均由使用者自行承担，开发者不承担任何责任。
4. **拒绝商业与恶意传播**：严禁将本项目或其衍生作品用于任何商业用途；
   严禁以修改、捆绑、伪装等形式恶意传播。转载与二次分发须完整保留本声明并注明出处。

如对本声明有异议或存在侵权疑虑，请通过 Issue 联系维护者。
