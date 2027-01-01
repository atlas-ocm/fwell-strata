# Where this code comes from

FWell Strata is a native Windows build of [Strata](https://github.com/Niko1221/Strata) for one Pascal card, the GTX 1080 Ti. Most of the code here was written by other people. This page says who wrote what and how to check it.

## Base tree

`engine/`, `terminal/`, `notices/` and `LICENSE` are Strata at a fixed commit plus four patches, applied in this order:

| Order | Change | Source | Author | Terms |
|---|---|---|---|---|
| 0 | Strata 0.1.73, commit `781d7d55abe30e99eb9394a8601f68536cf99f6c` | [Niko1221/Strata](https://github.com/Niko1221/Strata/tree/781d7d55abe30e99eb9394a8601f68536cf99f6c) | Niko1221 and the Strata contributors | MIT |
| 1 | `strata-sm61-port.patch` | [sm_61-Strata-Special-Kernels](https://github.com/7mz4-dev/sm_61-Strata-Special-Kernels/tree/ad1472d12a87b801c54521438c7820f8cf9ba1cc) `ad1472d` | 7mz4-dev, built on the P100 work of zzzprojectpage | MITNC-1.0, see below |
| 2 | `strata-iqtypes-sm61.patch` | same | 7mz4-dev; described by them as coming from Strata | MIT |
| 3 | `strata-sm61-turbo-opt.patch` (Turbo V1) | same, [PR 16](https://github.com/7mz4-dev/sm_61-Strata-Special-Kernels/pull/16) | Myrinia | MIT, confirmed by the author in [PR 24](https://github.com/7mz4-dev/sm_61-Strata-Special-Kernels/pull/24) |
| 4 | `patches/windows/0001-msvc-pascal-macro.patch` | this project | atlas-ocm | MIT |

The fourth patch renames one variable: the Windows headers define `pascal` as a macro. It changes no arithmetic. The port's `strata-usage-percent-fix.patch` (one format string in the help text) is **not** applied.

Only `engine/`, `terminal/`, `notices/`, `LICENSE` and `.gitattributes` are kept from Strata. Its desktop app, website documents and community benchmark reports are not included.

SHA-256 of the patch files as downloaded:

```text
4e1f20bc9161ed3b204c89897acced12a25be1008e44d18a4379cc8e7dd2ba7d  strata-sm61-port.patch
b18a7b54b879bce69e5a8cbd7b51428a5759f6a99a90cc526aeb5ce7c894850b  strata-iqtypes-sm61.patch
b2f64019ace55fdf219c9e595bb66176bf68eb247fd0e7d91127da2807f473fe  strata-sm61-turbo-opt.patch
b92d0c7f1b59aef421346097182a5261d5c8ae1ce80951f59804f4bf3011732b  patches/windows/0001-msvc-pascal-macro.patch
```

### Check it yourself

In Git Bash, from an empty folder, with `FWELL` set to your clone of this repository:

```bash
git init strata && cd strata && git config core.autocrlf false && git config core.longpaths true
git fetch --depth 1 https://github.com/Niko1221/Strata.git 781d7d55abe30e99eb9394a8601f68536cf99f6c && git checkout FETCH_HEAD
BASE=https://raw.githubusercontent.com/7mz4-dev/sm_61-Strata-Special-Kernels/ad1472d12a87b801c54521438c7820f8cf9ba1cc/sm61/patches
for p in strata-sm61-port strata-iqtypes-sm61 strata-sm61-turbo-opt; do curl -fLO $BASE/$p.patch && git apply --index $p.patch; done
git apply --index "$FWELL/patches/windows/0001-msvc-pascal-macro.patch"
git rev-parse "$(git write-tree):engine" "$(git write-tree):terminal"
git -C "$FWELL" rev-parse HEAD:engine HEAD:terminal
```

The last two commands must print the same two tree ids.

## Hybrid changes

The Hybrid engine is the base tree plus two patches from `patches/hybrid/`. The Default engine has neither of them.

| Patch | What it does | Origin |
|---|---|---|
| `0001-up32.patch` | On windows of up to 5 positions, one thread group computes 32 columns of the hyper-connection up-projection and quantizes them itself. Wider windows keep the base path. Switched on by `FW_GR32_MAX_T=5` | Own SM 6.1 implementation by atlas-ocm. The idea of a 32-column up-projection comes from nentor's [Strata PR 8778](https://github.com/Niko1221/Strata/pull/8778), which targets SM 8.6; its code was not copied |
| `0002-zero-copy-combine.patch` | The combine step reads finished CPU expert results directly from mapped pinned RAM instead of copying them first. The wait for the CPU stays. Switched on by `STRATA_ZERO_COPY_COMBINE=1` | Reduced backport by atlas-ocm of osnoser1's [Strata PR 9539](https://github.com/Niko1221/Strata/pull/9539). The DMA part of that PR is not included |

Not included: osnoser1's [PR 8528](https://github.com/Niko1221/Strata/pull/8528). It repairs a path that only runs with `STRATA_FUSE_HEAD_GR=1`. Both FWell engines leave that switch off, so the base tree still has the original code there. Do not turn it on.

## The P100 code and MITNC-1.0

The owner of the Pascal port [answered our license question](https://github.com/7mz4-dev/sm_61-Strata-Special-Kernels/issues/23#issuecomment-8176304402): the main sm_61 port is built on zzzprojectpage's P100 work, which is to be credited and followed under MITNC-1.0.

The [P100 repository](https://github.com/zzzprojectpage/P100-Strata-Special-Kernels) carried an MIT license from 16 December 2026 and MITNC-1.0 from 20 December 2026. We could not establish which text applies to each borrowed fragment, so we follow the port owner's answer and apply MITNC-1.0 to everything `strata-sm61-port.patch` adds or changes, without separating individual lines. The full text is in [LICENSES/MITNC-1.0-P100.txt](LICENSES/MITNC-1.0-P100.txt).

## Written for this project

`fwell/`, `profiles/`, `launchers/`, `packaging/`, `Build.ps1`, `models.lock.json`, the documents and the two Hybrid patches: atlas-ocm.
