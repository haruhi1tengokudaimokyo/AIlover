# 四轮聊天行为实验的离线源码恢复

从仓库根目录运行下面的命令。恢复工具使用 Python 标准库，先校验压缩包，再把 8 个原始快照写入 `backend/evaluations/reply-behavior-20261202/` 及其 `round2`、`round3`、`round4` 子目录。每个目录都有 `baseline-source.json` 和 `candidate-source.json`。工具逐文件核验 SHA-256，保留已有的相同文件，遇到不同文件会中止并列出路径。

```powershell
python scripts/restore_reply_behavior_sources.py
```

在其他目录验证恢复时，可指定一个空目录。

```powershell
python scripts/restore_reply_behavior_sources.py --destination ./snapshot-check
```

| 发布文件 | SHA-256 |
| --- | --- |
| `reply_behavior_frozen_sources_20261203.zip` | `5c52d603d8d63c37bd4cc371c3afc6b01f61dc1b34c0ccfd84026c1e6fcb0090` |
| `reply_behavior_round4_fixtures_20261203.json` | `834cbaac239780a8f97ea36ba14695420aa15c4bbdfd8fc1d96c1ca5202b5381` |

压缩包将 72 个模块引用去重为 23 份自有 Python 源码和一个恢复清单。清单保留模块顺序和原始哈希，恢复后的 8 个文件与实验时的 JSON 逐字节相同。可在 `docs/evaluation/DEFAULT_CHAT_SCORES_20261203.json` 查到每轮、每个实验臂的源快照指纹。打包审查涵盖已知部署标识和密钥、常见凭据格式，以及 7,234 段本机角色语句与源码字符串的连续 14 个中日文字符重合检查。8 个源快照均通过。包中不收录环境配置、角色资料库、训练集或实际聊天轨迹。

第四轮单独附上的夹具含 20 个研究人员编写的合成场景、40 条用户侧输入以及接受的答案规则。评测脚本会核验其冻结哈希，首次使用时复制到本地结果目录。前三轮场景由评测脚本确定性构造。

完成恢复、安装项目后端依赖并配置有访问权限的模型服务及项目运行资料后，可按各轮运行 `scripts/benchmark_reply_behavior.py --round N --arm baseline` 或 `--arm candidate`。历史快照缺失时，脚本提示先恢复。重新生成会产生模型费用，云服务独立采样的回答与时延可能变化。公开汇总给出了历史成绩；验算历史请求体或重用原有评判缓存，还需原实验持有者本地保存的轨迹。
