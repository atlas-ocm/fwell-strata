# Quick Start

## Before you download

- Windows 10 or 11, x64, and a GTX 1080 Ti with 11 GB.
- A processor with AVX2.
- 40 GB of RAM or more. About 22 GB must be free when the server starts, so close browsers and Docker first.
- 55 GB of free disk space for the model, plus about 3 GB for the unpacked program.
- An NVIDIA driver that supports CUDA 12.8 (570 or newer). Tested with 581.57.

The ZIP contains Python, the CUDA runtime and the Visual C++ runtime. You do not need administrator rights.

## 1. Get the model files

Put both files into one folder, for example `D:\Models\Qwen4`. Both downloads are public and need no account. Read the licenses on their pages first.

| File | Size | SHA-256 |
|---|---|---|
| [Qwen4-35B-A3B-llama_cpp-IQ4_XS-32.0GB.gguf](https://huggingface.co/omko-ai/Qwen4-35B-A3B-llama_cpp-GGUF/resolve/69b76499bd4bbda6f2c9f1d31af9203c83dda41d/Qwen4-35B-A3B-llama_cpp-IQ4_XS-32.0GB.gguf) by Omko, OOML license | 32,036,540,288 bytes | `e368c3b2ab852aeff5ca6b121d03c4956dd2c794ecd4bb9d2bd6e7dce564c231` |
| [mtp-Qwen4-35B-A3B-Q8_0.gguf](https://huggingface.co/unsloth/Qwen4-35B-A3B-GGUF/resolve/e1bd2361e113c6445bcacb4f1f9c8b99e46a2dda/MTP/mtp-Qwen4-35B-A3B-Q8_0.gguf) by Unsloth, Apache-2.0 | 2,006,805,984 bytes | `09ee7bbed8eb6e8108c4d5eadbfb34f24e899a74ebae65a6675e7b0d660d7cf6` |

Keep both files. The program reads part of the large one directly while it runs.

## 2. Check and prepare

Open PowerShell in the unpacked folder:

```powershell
.\Check.cmd
```

`Check` lists what is ready and what is missing. "Not prepared yet" is normal at this point.

```powershell
.\Prepare-Model.cmd "D:\Models\Qwen4"
```

This verifies both files, then creates the working files. It never changes your downloads. It asks before fetching two small files (131 KB and 13 KB) from the Pascal port's repository; after that everything works offline. By default the result goes to `user\model` inside the program folder. To use another drive:

```powershell
.\Prepare-Model.cmd "D:\Models\Qwen4" --data-dir "E:\fwell-model"
```

If it is interrupted, run it again. If everything is already prepared, it only verifies the files. If you move the two downloaded files later, run the same command with their new folder; nothing is converted again.

## 3. Start

```powershell
.\Start.cmd
```

Loading takes one to three minutes. Wait for `Ready: http://127.0.0.1:18141/v1`, then open a second PowerShell window and send a request:

```powershell
$body = @{
  model = 'qwen4-35b-a3b-iq4_xs'
  messages = @(@{ role = 'user'; content = 'What is 17 * 23? Answer with the number only.' })
  max_tokens = 64
  temperature = 0
  chat_template_kwargs = @{ enable_thinking = $false }
} | ConvertTo-Json -Depth 5
$reply = Invoke-RestMethod -Uri 'http://127.0.0.1:18141/v1/chat/completions' -Method Post -ContentType 'application/json; charset=utf-8' -Body $body
$reply.choices[0].message.content
```

The answer should be `391`. Any program that can talk to an OpenAI-compatible server can use the same address with any API key.

Stop the server with Ctrl+C in its window. Start only one server at a time.

## If something goes wrong

| Message | What to do |
|---|---|
| Port 18141 is already in use | Another program has the port. Close it yourself, or use `.\Start.cmd --port 18142` |
| Not enough RAM, or loading is very slow | Close browsers, Docker and WSL (`wsl --shutdown`), then try again |
| SHA-256 does not match | The download is damaged or a different file. Download it again |
| Untested hardware | The program may start, but nobody has checked it on your card |

Logs are in `user\runs`. They contain your prompts, so check them before you share them.

## Remove it

Delete the program folder. If you chose another data folder, delete that too. Your two downloaded GGUF files are separate; delete them if you no longer need them. Nothing is installed in Windows, and there are no services or autostart entries.
