# Benchmarks

The numbers for this release are in the [release notes](https://github.com/atlas-ocm/fwell-strata/releases/tag/v0.1.0-alpha) and, with every raw record, in `benchmarks-v0.1.0-alpha.zip` next to the download. They are not in this file because they are measured on the finished ZIP, which is built from this commit.

## Recalculate our tables, no GPU needed

Unpack the program ZIP and the benchmark ZIP, then:

```powershell
.\Verify-Results.cmd "D:\benchmarks-v0.1.0-alpha\full"
```

It checks the records against each other and against the plan, prints the tables and ends with an error if anything does not fit. It detects changed token counts, engine hashes, profiles, durations, repeats and missing lines.

## Run it on your computer

Prepare the model first. Stop the server and close other programs that use the GPU.

| Command | What it runs | Purpose |
|---|---|---|
| `.\Bench.cmd quick` | One new process: P1, the first P3, then the same P3 three times | Check the installation. Too short to compare engines |
| `.\Bench.cmd full` | Four new processes in the order Default, Hybrid, Hybrid, Default; 44 requests | The main table |
| `.\Bench.cmd long` | One process with the coding profile: three 128K cases with a tool call, a short request after them, eight small checked tasks | Does long context really work |

Add `hybrid` to `quick` or `long` to test that engine. Results go to `results\`.

## The prompts

P1 to P5 come from the [Pascal port's benchmark](https://github.com/7mz4-dev/sm_61-Strata-Special-Kernels/blob/ad1472d12a87b801c54521438c7820f8cf9ba1cc/sm61/bench/run_5prompt_bench.py) at a fixed revision, checked by SHA-256 before use, with the fixed nonce `bench-v1`. Temperature 0, seed 42, thinking off, streaming.

| Step | Prompt tokens | Answer limit | Measures |
|---|---:|---:|---|
| P1 | about 99 | 256 | Short prompt, start of the process |
| P2 | about 1,678 | 256 | Code question |
| P3, first | about 7,094 | 256 | Cold: nothing reused |
| P4 | about 28,427 | 128 | Reading a long prompt |
| P5 | about 91,487 | 128 | Two codes hidden in the text must appear in the answer |
| P3, primer | about 7,094 | 256 | Brings P3 back after P5. Reported, never counted as warm |
| P3, warm 0 to 4 | about 7,094 | 256 | The same request again. Nearly all of the prompt is reused |

"Warm" means the prompt is already in the cache and the engine has already adapted to this text. It is the best case, not typical chat speed. The engine decides what is reused; the tables use its own counters, not the request's `cache_prompt` flag.

The long test uses our own open generator with fixed seeds. Each case fills the 131,072-token window except for the answer and the tool result. The model must call a local function correctly, use its result and return three values from the start, middle and end of the text. We call 128K working only if all three cases pass completely.

## How the numbers are calculated

```text
TTFT               = first generated piece - send
HTTP time          = end of the stream - send
client decode rate = (answer tokens - 1) / (end of the stream - first generated piece)
engine decode rate = sum of generated tokens / sum of engine decode time
prefill rate       = sum of newly read tokens / sum of engine prefill time
```

Percentages are calculated from the rounded values shown next to them. A value that was not measured is left empty, never zero. All times come from one monotonic clock in the client. GPU readings cover the whole card, not one process.

Two processes per engine are too few for a statistical claim. The tables therefore show the spread between processes next to the difference between engines. If the spread is larger, there is no measured winner.

## Do both engines calculate the same?

We checked this separately from the speed tests. Both engines read the same 1,500 tokens and were then made to follow the same 640 tokens, with 3,500 experts fixed on the GPU, cache adaptation off and the prompt's experts all on the GPU. Every raw 32-bit output value and every window hash was compared with Default.

| Windows checked | Hybrid, changes off | UP32 only | Zero Copy only | Both |
|---|---|---|---|---|
| Real drafts, windows of 1 to 6 and 8 tokens, 143 rejected drafts | identical | identical | identical | identical |
| Exactly 4, 5, 6 and 8 tokens | identical | identical | identical | identical |

UP32 is used for windows of up to 5 tokens; larger windows use the old path. NVIDIA's profiler showed the switch.

This covers one text, not every possible input. In normal use the engine chooses by measured speed how much work the CPU takes, and the CPU rounds slightly differently. The same question can therefore get a slightly different answer in another run, even at temperature 0, with either engine.

## Earlier numbers

[gtx-code-bench](https://github.com/atlas-ocm/gtx-code-bench) has results from earlier builds on the same card. There the warm P3 median was 137.49 tokens per second for the earlier control build and 137.89 for the earlier Hybrid, a difference within the noise. Those builds are not the files in this release.

## Share your result

You are welcome to open an issue with this information. Nothing is sent automatically.

```text
Release ZIP SHA-256:
GPU and driver:
CPU:
RAM (size, speed, free before start):
Windows build:
Command:
summary.md:
Anything unusual (other programs running, overclocking):
```

Do not attach `user\runs` or complete logs: they can contain your prompts and folder names.
