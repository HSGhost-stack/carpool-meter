---
name: check-carpool-quota
description: 查询车队 3 个关联账号的实时额度使用情况（近 5 小时与近 7 天），或上报一次官方 /usage 校准数据。当用户问“查下车队额度”、“看看大家用了多少”、“记录官方剩余额度”时触发。
---

# 车队额度查询与校准

用于向你们部署在 Linux 小服务器上的共享记账服务查询所有关联成员的实时用量，或记录一次官方 `/usage` 校准快照。

## 操作方式

1. **查看全车实时用量**：
   在插件目录下执行：
   - Linux / macOS：`python3 scripts/quota_hook.py --status`
   - Windows：`python scripts/quota_hook.py --status`（或 `py -3 scripts/quota_hook.py --status`）

   把命令输出整理成简洁清晰的表格展示给用户（包含每个成员近 5 小时、近 7 天的使用比例、模型分布以及全车估算总消耗）。

2. **记录官方 `/usage` 剩余百分比校准**：
   当用户告知刚用 `/usage` 看到官方剩余百分比（例如 62%）时，执行：
   - `python3 scripts/quota_hook.py --calibrate 62 --note "用户手动校准"`
   反馈校准成功即可。
