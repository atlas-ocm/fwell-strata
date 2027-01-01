# FWell Strata — Windows Pascal Edition

## RTX 5090 Laptop · FWell MTP profile on stock Strata

An [independent test](docs/BLACKWELL.md) ran Qwen4-35B-A3B UD-IQ4_XS on the **same upstream Strata 0.1.100 binary** in both cases. Only the MTP settings changed. The test did not use the Pascal build below.

| P3 benchmark | Control | FWell MTP | Change |
|---|---:|---:|---:|
| First request, decode (tokens/s) | 234.5 | **309.4** | **+31.9%** |
| Repeat, decode (tokens/s) | 280.1 | **336.2** | **+20.0%** |
| First request, total time (ms) | 2,246 | **1,959** | **−12.8%** |

P3 is a repetitive log. Each request read all 7,094 input tokens and generated 256. These are medians across four control processes and three using the FWell profile on one laptop.

[Settings and method](docs/BLACKWELL.md#mtp-settings) · [Raw measurements (CSV)](docs/blackwell-benchmark.csv) · [Contributed by @simplydominus1-cpu](https://github.com/atlas-ocm/fwell-strata/pull/1)

## GTX 1080 Ti · FWell Strata v0.1.0-alpha

[![FWell Strata on a GTX 1080 Ti with Qwen4-35B-A3B IQ4_XS. Default generated 144.11 tokens/s on warm P3 and passed 3 of 3 separate 128K context tests.](https://github.com/user-attachments/assets/e60c3348-ae59-4678-8f2f-3c86bb034e3f)](https://github.com/atlas-ocm/fwell-strata/releases/tag/v0.1.0-alpha)

Runs **Qwen4-35B-A3B (IQ4_XS)** natively on Windows with one **GTX 1080 Ti (11 GB)** and a local OpenAI-compatible server. No WSL, no compiler, no Python installation.

In v0.1.0-alpha, the Default engine generated **144.11 tokens/s** (median of 10 warm P3 runs with 7,089 of 7,094 input tokens cached). In a separate run with the coding profile, it passed **all three 128K tool-use tests**.

**[Download the Windows ZIP](https://github.com/atlas-ocm/fwell-strata/releases/download/v0.1.0-alpha/fwell-strata-v0.1.0-alpha-windows-x64-sm61.zip)** · [Quick Start](docs/QUICKSTART.md) · [Benchmarks](docs/BENCHMARKS.md) · [Release notes and measured speeds](https://github.com/atlas-ocm/fwell-strata/releases/tag/v0.1.0-alpha)

> **License, please read.** This package mixes licenses. Both engines contain the Pascal port built on P100 kernels under **MITNC-1.0**, which excludes certain parties and must be passed on with every copy. The rest is mainly MIT, plus NVIDIA's CUDA runtime terms. It is not "MIT only". See [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).

This is an alpha, tested on one computer. It is a fork of [Strata](https://github.com/Niko1221/Strata), not an official Strata release and not an NVIDIA product.

## What it was tested on

| Part | Tested |
|---|---|
| GPU | one GeForce GTX 1080 Ti, 11 GB, WDDM driver 581.57 |
| CPU | Intel Core i9-9900K (AVX2 is required) |
| RAM | 40 GB DDR4-2400. About 22 GB must be free before you start |
| System | Windows 10 x64, build 19045 |
| Model | Qwen4-35B-A3B IQ4_XS by Omko, with the MTP draft layer by Unsloth |
| Disk | 34 GB for the downloaded model files plus about 21 GB for prepared files |

Other Pascal cards, cards with 8 GB, several GPUs, other models and other GGUF files are **untested**. Do not expect them to work.

## Start

1. Install a current NVIDIA driver. Nothing else needs installing.
2. Unpack the ZIP, for example to `D:\fwell-strata`.
3. Download the two model files named in the [Quick Start](docs/QUICKSTART.md) into one folder.
4. In PowerShell, in the unpacked folder:

```powershell
.\Check.cmd
.\Prepare-Model.cmd "D:\Models\Qwen4"
.\Start.cmd
```

The server listens on `http://127.0.0.1:18141/v1`, on your computer only. Press Ctrl+C to stop it.

## Which mode to use

| Mode | Command | Use it for |
|---|---|---|
| Default | `.\Start.cmd` | Everyday work, coding, long context. The K/V cache grows up to 262,144 tokens and shrinks again |
| Hybrid | `.\Start.cmd hybrid` | Trying two experimental GPU changes: UP32 and Zero Copy Combine. In our earlier tests the gain was within the noise |
| Benchmark | `.\Bench.cmd quick`, `full`, `long` | Checking your installation and comparing with published numbers |

Default never switches to Hybrid by itself.

## How it uses memory

Qwen4-35B-A3B is a mixture-of-experts model: only a few of its 10,240 experts work on each token. All of them stay in system RAM (about 16 GB, pinned), and the GPU keeps as many of the frequently used ones as fit. The CPU computes the rest. This is why free RAM and memory speed matter as much as the graphics card.

## Build it yourself

You need Visual Studio 2022 Build Tools with C++, a Windows SDK, CUDA Toolkit 12.8, CMake, Ninja and Git. CUDA 13 no longer supports this card.

```powershell
.\Build.ps1 -Variant both
```

Details are in [docs/BUILD.md](docs/BUILD.md). [UPSTREAM.md](UPSTREAM.md) lists every source revision and shows how to verify this tree against the originals.

## Related projects

- [fwell.cpp](https://github.com/atlas-ocm/fwell.cpp) is our llama.cpp fork. It is a different engine with different model files.
- [gtx-code-bench](https://github.com/atlas-ocm/gtx-code-bench) holds the earlier experiments. Its numbers come from earlier builds, not from this release.

## Credits

Niko1221 and the Strata contributors (engine and server), 7mz4-dev (Pascal sm_61 port), zzzprojectpage (P100 kernels), Myrinia (Turbo DP4A kernels), osnoser1 (Zero Copy Combine), nentor (the UP32 idea). [UPSTREAM.md](UPSTREAM.md) says who wrote which part.
