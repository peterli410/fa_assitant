# Family Door Assistant

https://github.com/user-attachments/assets/79d3eafe-6e8a-4785-9b45-61668c70f0a6

https://github.com/user-attachments/assets/b549fa27-44e7-432e-b76a-b9ea5452cabf


https://github.com/user-attachments/assets/e5efcdd3-5526-4501-9708-e9dc9b7f67cc



## Overview

Run the application from `agent_manager.py`, the voice-facing assistant and
main entry point. The manager handles speech input/output, sends requests to
the configured LLM, discovers MCP tools, and starts local MCP server processes.

| Component | Responsibility |
| --- | --- |
| `agent_manager.py` | Voice workflow, LLM requests, MCP tool routing, and reminder delivery |
| `reminder_mcp_server.py` | Reminder schedules and persistent reminder state |
| `memory_mcp_server.py` | Search and manage persistent user memories |
| `talk_mcp_server.py` | Web search, news, location, weather, and local-time tools |
| `nas_dlna_mcp_server.py` | Index NAS media metadata and control compatible DLNA TVs |

The first three MCP servers start by default. The NAS server is optional and is
configured under `mcp.servers.nas_dlna`. The NAS server is named
`nas_dlna_mcp_server.py` in this project and uses `nas_media_service.py`.

```mermaid
flowchart TD
    User[User voice request] --> Manager[agent_manager.py]
    Manager <-->|MCP over stdio| Reminder[reminder_mcp_server.py]
    Manager <-->|MCP over stdio| Memory[memory_mcp_server.py]
    Manager <-->|MCP over stdio| Talk[talk_mcp_server.py]
    Manager -.->|Optional, configured in config.yaml| NAS[nas_dlna_mcp_server.py]
    Reminder --> ReminderData[(Reminder state)]
    Memory --> MemoryData[(Memory state)]
    Talk --> Providers[External information providers]
    NAS --> NASService[nas_media_service.py]
    NASService --> Index[(SQLite media index)]
    NAS --> TV[DLNA TV and NAS media endpoint]
```

The manager discovers each connected server's tools and makes them available to
the LLM. Each MCP server owns its domain logic and data. Additional MCP servers
can be added by implementing a server and registering its command and arguments
under `mcp.servers` in `config.yaml`; the manager can then discover and route to
its tools alongside the existing servers.

## Configure and Run

1. **Install Python dependencies.** From the project root, create a virtual
   environment and install the pinned packages. Install any native audio or
   GPIO libraries required by your platform and hardware.

   ```bash
   python3 -m venv .venv
   source .venv/bin/activate
   python -m pip install --upgrade pip
   python -m pip install -r requirements.txt
   ```

2. **Configure the LLM.** In `config.yaml`, select `deepseek`, `azure`, or
   `openai` under `inference_model.model_provider`. Set that provider's model,
   endpoint, and API credentials. Keep real credentials private and out of
   version control.

3. **Configure audio and models.** Review `wake_up`, `speak_to_text`, and
   `text_to_speak` for your hardware and model choices. Verify the model paths
   and that the required WAV prompts are present in the directory configured by
   `raw_voice.file_path` (default: `raw_audio/`).

4. **Optionally enable NAS/DLNA.** The `mcp.servers.nas_dlna` entry starts
   `nas_dlna_mcp_server.py` as an MCP server. Its values map a local NAS mount to
   media URLs that the TV can open directly:

   ```yaml
   mcp:
     servers:
       nas_dlna:
         command: "/opt/assistant/.venv/bin/python3"
         args:
           - "nas_dlna_mcp_server.py"
           - "--nas-root"
           - "/mnt/nas/photos"       # Local read-only mount of the photo share
           - "--nas-base-url"
           - "http://192.168.1.20:8080/photos/" # TV-accessible URL for the same files
           - "--database"
           - "nas_media_photo_index.sqlite3"     # Local SQLite index
           - "--timezone"
           - "Asia/Shanghai"
           - "--source-ip"
           - "192.168.1.10"         # Assistant host LAN IPv4
         cwd: "."
   ```

   Mount the NAS first; its directory structure must correspond to the HTTP
   base URL. The TV must reach the NAS URL directly, and the assistant host,
   NAS, and TV should be on the same trusted LAN. Replace every example address
   and path for your network. If the host has multiple network interfaces,
   set `--source-ip` to its LAN IPv4 address. DLNA discovery and media playback
   require a compatible TV renderer. See [NAS_DLNA.md](NAS_DLNA.md) for
   prerequisites and troubleshooting.

   The other three servers start by default.

5. **Start the application from the project root.** Relative configuration,
   data, and asset paths are resolved from the working directory. The manager
   starts its configured local MCP servers with the same Python interpreter.

   ```bash
   .venv/bin/python -u agent_manager.py
   ```

   Stop with Ctrl+C. Do not start the legacy `reminder_agent.py`,
   `memory_agent.py`, or `talk_agent.py` alongside the manager; they can conflict
   with the MCP servers over reminder and memory state.

## MCP Servers

### Reminders

`reminder_mcp_server.py` is backed by `reminder_service.py`. It supports
one-shot and recurring schedules, and persists reminders and pending
notifications in `reminder_mcp_state.json`. The manager polls pending reminders
independently of user requests and acknowledges them after successful speech.
Delivery is at-least-once, so a crash after speech but before acknowledgement
can cause a reminder to be repeated. Run only one server per data directory.

The server can also run independently for MCP development. For example:

```bash
.venv/bin/python reminder_mcp_server.py --transport streamable-http --port 8001
```

The HTTP endpoint is `http://127.0.0.1:8001/mcp`; it binds to loopback and has
no authentication, so do not expose it publicly.

### Memory

`memory_mcp_server.py` is backed by `memory_service.py`. It provides tools to
save, search, list, update, and delete memories. The service does not make LLM
calls; the manager interprets the request and selects tools. Memory data can
contain sensitive information, so protect its data directory.

### Talk

`talk_mcp_server.py` is backed by `talk_service.py`. Its tools provide public
web search, recent news, location lookup, weather and forecasts, and local-time
context. It has no embedded LLM and does not access saved memories. The manager
uses the returned information to form a response.

### NAS and DLNA

`nas_dlna_mcp_server.py` indexes NAS file metadata and controls compatible DLNA
TVs. Configure it in `mcp.servers.nas_dlna` with:

- `--nas-root`: local, read-only mounted NAS directory.
- `--nas-base-url`: TV-accessible HTTP(S) base for the same directory.
- `--database`: local SQLite index path.
- `--timezone`: timezone used for date searches.
- `--source-ip`: optional LAN IPv4 address for SSDP discovery.

The server does not read, proxy, or transcode media bytes; the TV opens the
mapped NAS HTTP URL directly. Keep the server on a trusted LAN and preserve the
relative directory layout between `--nas-root` and `--nas-base-url`. See
[NAS_DLNA.md](NAS_DLNA.md) for runtime behavior and troubleshooting.

## Development

The manager and MCP servers use MCP Python SDK 2.x. Local servers communicate
with the manager over stdio; HTTP mode is intended for standalone development
and testing. To override a server command, arguments, environment, or working
directory, add or update its entry under `mcp.servers` in `config.yaml`.

Run the hardware-free test suite with:

```bash
.venv/bin/python -m unittest discover -s test -v
```

Focused audio and wake-up tests:

```bash
PYTHONPATH=test .venv/bin/python -m unittest test_audio_delivery test_agent_orchestrator.AgentManagerWakeupTests -v
```

NAS prerequisites and verification are documented in [NAS_DLNA.md](NAS_DLNA.md).
