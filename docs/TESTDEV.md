# test-dev 用例同步与执行

`afxx testdev` 提供本地下载 test-dev、按源码 import 识别框架、按框架选择 Python 环境执行的入口。

## 下载用例

```bash
afxx testdev sync [--repo URL|PATH] [--ref master] [--cache-dir DIR] [--suite AutoFuse]
```

- 默认仓库：`https://gitcode.com/cann/test-dev.git`；
- 默认 mirror：`~/.cache/afxx/testdev`；
- 使用 `git clone --no-checkout --depth 1 --filter=blob:none`（远程仓库）避免 checkout 全仓库；
- 仅枚举 `smoke-testing/cann-ge/feature/<suite>/<iter>/<feature>/<case>.py`。

## 框架识别

`afxx testdev list --classify` 读取用例源码做静态 AST import 分析：

- `import tensorflow` / `from tensorflow ...` → `TF`
- `import torch` / `import torch_npu` / `from torch ...` → `PyTorch`
- 同时导入或都未导入 → `UNKNOWN`

识别结果仅作为执行环境选择依据；`UNKNOWN` 时执行命令必须通过 `--framework` 指定，或在交互终端选择。

## 执行

```bash
afxx testdev run --case <路径或 case 名> [--framework tf|pytorch] \
  [--env-root DIR] [--python PATH] [--device 0] [--dump] [--dry-run]
```

框架到环境 profile 的映射：

| framework | profile | 默认 Python |
| --- | --- | --- |
| `TF` | `tf` | `<env-root>/tf/venv/bin/python`（加载 `<env-root>/tf/tfplugin`） |
| `PyTorch` | `inductor` | `<env-root>/inductor/venv/bin/python` |

`--env-root` 默认 `$AFXX_ROOT/envs` 或 `~/afxx-workspace/envs`；TF profile 可由 `scripts/install_tf115_env.sh` 安装。

执行时会在独立工作目录物化用例所需的 `libs/`、`config/`、`xfusion_fmk.py` 和用例文件，设置 `ASCEND_PROCESS_LOG_PATH`，并调用：

```bash
<python> xfusion_fmk.py <iter> <feature> <case> <device>
```

`--dry-run` 只输出框架、profile、Python 路径和命令，不物化也不执行。
