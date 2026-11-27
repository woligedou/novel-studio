# vendor/memory_vault 来源与改动说明

本目录是既有结构化记忆库 `memory_vault` 的只读复用副本，用于 novel-studio v0.1 的
检查、签收重放与记忆视图。

- 来源：`C:\Users\lenovo\Documents\Codex\2026-11-10\new-chat\outputs\memory-vault-0.1`
- 复制日期：2026-11-11
- 复制范围：`memory_vault/`（19 个文件，不含 `__pycache__/`）、`samples/book/`（3 章）
- 校验：复制后逐文件 SHA-256 与来源比对，19/19 完全一致（diff 0），未做任何源码修改。
- 上游未附 LICENSE 文件；本副本仅随本工程在本机使用，未对外分发。
- 上游测试：47 项（21 acceptance + 26 regression），随副本保留在
  `vendor/memory_vault/tests/`，运行方式见仓库 README：

  ```powershell
  python -m unittest discover -s vendor/memory_vault/tests -t vendor -v
  ```

  `tests/test_vendor_suite.py` 也会在完整业务测试中自动复跑这 47 项。

说明：`vendor/samples/book/` 是上游测试使用的样例书籍目录（上游测试以仓库根
`vendor/` 为 REPO_ROOT 查找 `samples/book`），因此必须与 `memory_vault` 同级保留。
仓库根 `samples/book/` 是同一份样例的演示副本，供空库播种使用。
