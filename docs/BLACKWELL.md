# FWell ideas on RTX 5090 Laptop (sm_120)

An independent, documentation-only benchmark of the release v0.2.48 / upstream engine 0.1.100, dated 2027-01-01. The Pascal FWell binary was not run and no FWell kernels were rebuilt. We measured existing upstream analogues and launch parameters on one laptop. This does not claim that FWell's Pascal optimizations are ineffective on sm_61.

### Setup

RTX 5090 Laptop 24 GB (sm_120, 82 SMs, driver 621.01), Core Ultra 9 275HX, 64 GB DDR5-5600, Windows 11. Strata 0.2.48, engine 0.1.100 cuda13, SHA-256 `bbf04b9b84978f1a5c2ba7e58c218007827b0ffad350e41839563bf47f2be75d`. Qwen4-35B-A3B Unsloth UD-IQ4_XS, int8 K/V, 131,072 context, `--expert-cache 9300`, `--prefill 4096`, 15 pool workers.

Requests: P1 to P5 from `run_5prompt_bench.py` (SHA-256 `a479114313d3937fe247df529f28ac01e2b810316acdb0170002cad5b9734ef0`), nonce `bench-v1`, temperature 0, seed 42, thinking off. Every run of an arm is a new server process. Values are medians over processes, with the lowest and highest process in brackets.

### MTP settings

Control: `--spec 3 --spec-min-p 0.5`. Profile: `--spec 8 --lookup-chain 2`, no `--spec-min-p`. Order A B B A A B, plus one control process from an earlier round. GPU power limit 147 to 160 W in the six paired runs.

| Decode, tokens/s | Control, 4 processes | Profile, 3 processes | Change |
|---|---:|---:|---:|
| P3, first | 234.5 [224.3–258.1] | 309.4 [298.8–318.3] | **+31.9 %** |
| P3, repeated | 280.1 [278.5–283.7] | 336.2 [333.5–339.2] | **+20.0 %** |
| P1 | 251.7 [248.9–256.3] | 251.1 [231.6–262.0] | not established |
| P2 | 226.1 [209.2–239.7] | 253.8 [226.3–279.9] | not established |
| P4 | 217.6 [214.7–232.3] | 232.6 [227.4–247.3] | not established |

The complete first P3 request took 1959 ms instead of 2246 ms (−12.8 %). Prompt reading did not change. The repeated P3 was read in full each time (0 reused tokens), so it is not comparable with the warm P3 in the FWell release notes.

An explicit `--spec-min-p` makes engine 0.1.100 switch off its default `STRATA_SPEC_COST=1`. The profile changes three settings at once; their separate effects were not measured.

### Hybrid changes

The laptop was limited to 55 W while its screen was locked. These runs have their own control in the same state, two processes per arm.

| Decode against control, % | P1 | P2 | P3 first | P3 repeated | P4 | P5 |
|---|---:|---:|---:|---:|---:|---:|
| `STRATA_ZERO_COPY_COMBINE=1` | −2.0 | −4.7 | −3.7 | +0.5 | −1.4 | −2.6 |
| `STRATA_HC_Q8_FAST=1` | +3.7 | −2.4 | −7.4 | −2.5 | −0.3 | −4.0 |

`STRATA_HC_Q8_FAST=1` is not UP32. It is the closest upstream sm_120 path: a cluster of four blocks owns one 32-column quantization group. The default on this card is `=2`, without the cluster.

The dispatch report confirmed that Zero Copy Combine was active for windows of two or more tokens. A likely reason for the missing gain is the cache: 9,300 of 10,240 experts fit on this card and 99.4 % of decode lookups hit VRAM. In one Hybrid log of the FWell release, 3,667 experts fit and 71 to 91 % hit, depending on the prompt. There are few CPU results left to copy.

### Answers

Control and profile passed the same 10 of 12 short checks and failed the same two. Both passed 33 of 33 checks in the long test (tool call, JSON, three values) at 32K, 128K and 250K tokens, with identical text. Logits were not compared bit by bit.

### Limits

- One computer. Two to four processes per arm are too few for a statistical claim.
- P3 is a repetitive log, which suits drafting. Other prompts gained less or nothing.
- Temperature 0 only. DFlash2 and contexts above 250K were not tested.
- No FWell or Strata 0.1.73 build for sm_120 was made, so this does not compare the patches on their own base.

### Credits

Zero Copy Combine: osnoser1, [Strata PR 9539](https://github.com/Niko1221/Strata/pull/9539). UP32 idea: nentor, [Strata PR 8778](https://github.com/Niko1221/Strata/pull/8778); sm_61 version, profile and long test: atlas-ocm. P1 to P5: 7mz4-dev. Engine: Niko1221 and the Strata contributors.

### Reproduction data

[blackwell-benchmark.csv](blackwell-benchmark.csv) contains the measured request metrics for P3 rounds, the full-power ordered pair, and short/long correctness comparisons. It excludes prompts, outputs, filesystem locations and process environments. Rows with incomplete comparisons are retained for transparency; do not combine power states. Rates in the table above use the client-side generation rate, not total request throughput. Test A and S8 as specified above with one fresh server process per arm, verify effective flags and power limit, and use the public P3 fixture. Quality check counts in the CSV refer to the boolean assertions for each request. No model files or third-party source code are included.
