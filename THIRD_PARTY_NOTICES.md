# Third-party notices

This package is a mix of licenses. It is **not** covered by one license, and it is not "MIT only": the Pascal port inside both engines carries **MITNC-1.0**, which excludes certain parties and must be passed on. Read [LICENSES/MITNC-1.0-P100.txt](LICENSES/MITNC-1.0-P100.txt) before you use or redistribute it.

## What applies to what

| Component | License | In the source | In the Windows ZIP | Text |
|---|---|---|---|---|
| Strata, Copyright (c) 2026 Niko1221 and the Strata contributors | MIT | `engine/`, `terminal/` | engines, `terminal/` | `LICENSE` |
| Pascal sm_61 port by 7mz4-dev, built on P100 kernels by zzzprojectpage | MITNC-1.0 | the files changed by `strata-sm61-port.patch`, under `engine/` and `terminal/` | both engines, `terminal/` | `LICENSES/MITNC-1.0-P100.txt` |
| Turbo V1 DP4A kernels by Myrinia | MIT | `engine/` | both engines | `LICENSE` has the same terms; author credit in `UPSTREAM.md` |
| Zero Copy Combine, after osnoser1's Strata PR 9539 | MIT, as a Strata contribution | `patches/hybrid/0002-...` | Hybrid engine | `LICENSE` |
| ggml and the vendored GGUF reader | MIT | `engine/third_party/ggml`, `strata-ggml`, `strata-gguf-py` | engines, converters | `LICENSE` beside the code |
| sfnx, Copyright (c) 2026 John Fink | MIT | `engine/third_party/sfnx` | engines | same folder |
| gufo, libstrix | MIT | `engine/third_party/gufo`, `libstrix` | notices only, AMD code paths | `NOTICE.md` in each folder |
| stb_image | MIT or public domain | `engine/third_party/stb` | engines | same folder |
| Zstandard decoder, Copyright (c) Meta Platforms, Inc. | BSD | `engine/third_party/zstd-dec` | engines | same folder |
| DFlash2 notices kept from Strata | MIT, Apache-2.0 | `notices/` | engines | `notices/` |
| KaTeX (chat page) | MIT | `terminal/serve/web/vendor/katex` | same | same folder |
| NVIDIA CUDA runtime, cuBLAS, cuBLASLt 12.8.1 | NVIDIA CUDA EULA, Attachment A redistributables | not included | `bin/cudart64_12.dll`, `cublas64_12.dll`, `cublasLt64_12.dll` | `LICENSES/NVIDIA-CUDA-12.8.1-EULA.txt` |
| Microsoft Visual C++ runtime 14.44 | Visual Studio distributable code | not included | `bin/msvcp140*.dll`, `bin/vcruntime140*.dll` | [Microsoft's terms](https://learn.microsoft.com/visualstudio/releases/2022/redistribution) |
| Python 3.12.10 embeddable package | PSF License | not included | `python/` | `LICENSES/PYTHON-3.12.10.txt` |
| NumPy 2.5.3 | BSD-3-Clause and others | not included | `python/Lib/site-packages` | `LICENSES/NUMPY-2.5.3.txt` |
| Jinja2 3.1.6, MarkupSafe 3.0.3 | BSD-3-Clause | not included | same | `LICENSES/JINJA2-3.1.6.txt`, `MARKUPSAFE-3.0.3.txt` |
| psutil 7.2.2 | BSD-3-Clause | not included | same | `LICENSES/PSUTIL-7.2.2.txt` |
| regex 2026.9.10 | Apache-2.0 and CNRI-Python | not included | same | `LICENSES/REGEX-2026.9.10.txt` |

The NVIDIA files are distributed only as part of this application and remain under NVIDIA's terms. You may not use them separately or modify them. The NVIDIA driver and the CUDA Toolkit are not included.

New files written for this project are offered under the MIT License, except where they contain or change code under other terms; those terms stay in force for that code. Because both engines contain the Pascal port, the engine binaries as a whole can only be passed on together with MITNC-1.0 and its Section 2.

## What you download yourself

| Item | License | Why it is not in the ZIP |
|---|---|---|
| Qwen4-35B-A3B IQ4_XS GGUF by Omko | Omko Open Model License (OOML) | 32 GB, and you must accept the license yourself |
| MTP draft layer Q8_0 by Unsloth | Apache-2.0 | Model file, taken from its publisher |
| `draft_vocab_32768.bin`, `run_5prompt_bench.py` | no license file at the source | Fetched once from the author's repository at a fixed revision and checked by SHA-256 |

Built with Qwen4-35B-A3B, licensed by Focsle AI Ltd. under the Omko Open Model License (OOML). The files that Prepare-Model makes from the model are derivatives under that license: keep them on your machine and do not publish them.

NVIDIA, GeForce and CUDA are trademarks of NVIDIA Corporation. This is not an NVIDIA product, and it is not an official Strata release.
