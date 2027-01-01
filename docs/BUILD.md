# Build from source

## Tools

| Tool | Used for the release |
|---|---|
| Visual Studio 2022 Build Tools, C++ x64 | MSVC toolset 14.44.35207 |
| Windows SDK | 10.0.26100.0 |
| CUDA Toolkit | 12.8 Update 1 (nvcc 12.8.93). CUDA 13 cannot build for this card |
| CMake, Ninja | 4.5.2, 1.13.2 |
| Git, Windows PowerShell 5.1 | any recent version |

You do not need a GPU to build.

## Build

```powershell
git clone https://github.com/atlas-ocm/fwell-strata.git
Set-Location fwell-strata
git checkout v0.1.0-alpha
.\Build.ps1 -CheckTools
.\Build.ps1 -Variant both
```

`-CheckTools` only shows which tools were found. The script uses the CUDA version in the `CUDA_PATH` variable. If that is not 12.x, name the right folder:

```powershell
.\Build.ps1 -Variant both -CudaRoot "C:\Program Files\NVIDIA GPU Computing Toolkit\CUDA\v12.8"
```

`Build.ps1` refuses to run with uncommitted changes. For each engine it creates a new folder under `\fws-build` on the same drive, exports the committed sources, applies the two patches from `patches/hybrid` for Hybrid only, and compiles from nothing. Then it checks that every CUDA image in the program is `sm_61`, lists the DLLs it needs, and writes hashes, options and tool versions to `variant-info.json`. Use `-DryRun` to see the commands first and `-Jobs 4` to use less memory.

The options that matter:

```text
CMAKE_BUILD_TYPE=Release            STRATA_ENABLE_CUDA=ON
CMAKE_CUDA_ARCHITECTURES=61         STRATA_EXPERIMENTAL_SM60=ON
STRATA_GEOMETRY=q4_lite             STRATA_BUILD_TESTS=OFF
```

`STRATA_GEOMETRY=q4_lite` makes the engine fit Qwen4-35B-A3B only.

Your file will differ from ours byte for byte even with the same tools. nvcc 12.8 does not always choose the same registers for the largest kernels: compiling `native_mmvq.cu` twice in one folder gave us two different files. In two full builds of Default, 40 of 3547 GPU functions differed this way. The build folder's name is also stored in the program.

## Make the ZIP

`packaging/package.py` builds the release ZIP from an allow-list. For each engine it takes `build\strata.exe` and `variant-info.json` from the folder that `Build.ps1` created. It also needs the CUDA and Visual C++ runtime folders, the Python 3.12.10 embeddable ZIP from python.org and the wheels listed in `build-info.json`. Run `python packaging/package.py --help` for the arguments.

## Run the tests

```powershell
python -m unittest discover -s selftest -t .
```

They need Python 3.12 but no GPU and no model.
