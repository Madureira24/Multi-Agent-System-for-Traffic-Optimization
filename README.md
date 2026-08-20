<div align="center">
# 🚦 SmartTraffic-MAS
 
### A Decentralized Multi-Agent Traffic Light Management System
 
[![Python](https://img.shields.io/badge/Python-3.10%2B-blue?logo=python&logoColor=white)](https://www.python.org/)
[![SPADE](https://img.shields.io/badge/SPADE-Multi--Agent-orange)](https://spade-mas.readthedocs.io/)
[![XMPP](https://img.shields.io/badge/Protocol-XMPP-green)](https://xmpp.org/)
[![Status](https://img.shields.io/badge/Status-Academic%20Project-lightgrey)]()
 
 
</div>
---
 
## 📌 About the Project
 
**SmartTraffic-MAS** is an urban traffic simulation built as a fully decentralized **Multi-Agent System (MAS)**, developed for a Multi-Agent Systems university course.
 
Instead of a central traffic controller, every traffic light is an **autonomous agent** that continuously negotiates its own green-light time against competing directions at its intersection, through a local arbiter agent. The system combines:
 
- Distributed negotiation driven by a **utility function (traffic pressure)**;
- An **organic anti-starvation mechanism** that guarantees fairness without forcing an artificial winner;
- **Green-wave** propagation between consecutive traffic lights;
- An **automatic topology parser** that turns a hand-drawn ASCII/Unicode city map into a network of interconnected agents;
- An asynchronous **vehicle ↔ traffic light handshake protocol** over XMPP.
All inter-agent communication is fully asynchronous over **XMPP**, using the [SPADE](https://spade-mas.readthedocs.io/) framework.
 
---
 
## ✨ Highlights
 
- 🧠 **Distributed arbitration** — every intersection has its own arbiter agent; there is no single central point of control.
- ⚖️ **Organic anti-starvation** — a red light accumulates pressure (`wait_bonus`) the longer it waits, guaranteeing it will eventually win the green without any artificial "turn-taking" counter.
- 🚫 **Zeno-effect prevention** — a minimum green duration (`MIN_GREEN_TIME`) and a hysteresis margin (`PRESSURE_MARGIN`) prevent the signal from flip-flopping too frequently.
- 🌊 **Dynamic green wave** — when a light turns green, it notifies the next light downstream in the flow direction, giving it an early pressure boost.
- 🗺️ **Map-driven topology** — a hand-drawn 32×32 grid is parsed automatically (intersection clustering via BFS, direction detection via arrow scanning, and per-intersection assignment).
- 🚗 **Asynchronous vehicle protocol** — vehicles (cars and buses, with different weights) join a queue, are granted crossing one at a time, and confirm their crossing — with timeout detection and recovery if a vehicle never responds.
- 📊 **Bridge to an external dashboard** — a Regularizer agent aggregates the state of every traffic light and periodically publishes it to an external UI agent.
- 🔌 **Built for external integration** — extension points ready for autonomous-vehicle agents, dynamic map management, and a graphical dashboard built by other course teams.
---
 
## 🏗️ Architecture
 
```mermaid
graph TD
    MAIN["main.py<br/>Map parser + Bootstrap"]
 
    MAIN -->|spawns| REG[RegularizerAgent]
    MAIN -->|1 per intersection| I1[IntermediaryAgent]
 
    I1 -->|spawns| T1[TrafficLightAgent · group A]
    I1 -->|spawns| T2[TrafficLightAgent · group B]
 
    T1 -- "heartbeat / traffic_report" --> I1
    T2 -- "heartbeat / traffic_report" --> I1
    I1 -- "grant / deny" --> T1
    I1 -- "grant / deny" --> T2
 
    T1 -- "flow (green wave)" --> T3[Next light]
 
    T1 -- "state (color + queues)" --> REG
    T2 -- "state (color + queues)" --> REG
    REG -- "system_status" --> UI[(External UI dashboard)]
 
    VEH[(Vehicle agents)] -- "subscribe / unsubscribe" --> T1
    VEH -- "subscribe / unsubscribe" --> T2
 
    MAP[(External map manager)] -. "map_update (stub)" .-> I1
```
 
### Agents
 
| Agent | File | Responsibility |
|---|---|---|
| **Orchestrator** | `main.py` | Parses the city map, derives the intersection topology, and spawns every `IntermediaryAgent`, `TrafficLightAgent`, and the `RegularizerAgent`. Gives the synchronized "go" signal to all agents. |
| **`IntermediaryAgent`** | `intermediary_agent.py` | One per intersection. Receives telemetry from the traffic lights it manages, sums pressure by group (A = horizontal, B = vertical), and decides which group gets the green, respecting minimum green time and the hysteresis margin. |
| **`TrafficLightAgent`** | `traffic_light_agent.py` | A Finite State Machine (`RED → TRANSITION → GREEN → YELLOW → RED`). Computes its own pressure/score, manages the vehicle queue, authorizes crossings one at a time, and propagates the green wave. |
| **`RegularizerAgent`** | `regularizer_agent.py` | Aggregates the state (color, queues) of every traffic light in the system and publishes a combined snapshot, once per second, to the external UI agent. |
 
---
 
## 🤝 Negotiation Model
 
### Utility function (a single light's pressure)
 
```
weighted_pressure = Σ (2 if bus, 1 if car)   — for every vehicle in the queue
score = (weighted_pressure × RED_TIME) + wait_bonus + priority_weight
```
 
The `IntermediaryAgent` sums the `score` of every light in the same group (A or B), producing an aggregated pressure per direction.
 
### Decision (hysteresis + minimum time)
 
- **Startup**: group A receives the first green.
- **Minimum green time** (`MIN_GREEN_TIME`): no switch can happen before this interval elapses, preventing rapid oscillation (the Zeno effect).
- **Switching the green**: the red group can only "steal" the green if its pressure exceeds the green group's by more than `PRESSURE_MARGIN` — a hysteresis margin that avoids switching over insignificant differences.
### Anti-starvation
 
There is no explicit "consecutive losses" counter. Instead, **waiting time is converted directly into pressure**: while a light is `RED`, its `wait_bonus` grows continuously (`+0.5` every 0.5 s). This organically guarantees that any light will eventually accumulate enough pressure to clear the hysteresis margin and win the green — without any special fairness rule.
 
### Green wave
 
When a light turns green while it had vehicles queued, it notifies the **next light in the flow direction** (`next_light`, computed automatically by the map parser) with its initial pressure. The receiver converts that value into a bonus (`value × WAVE_BONUS_MULTIPLIER`) and adds it to its own `wait_bonus`, speeding up its own turn to open.
 
---
 
## 🚗 Vehicle Protocol (Asynchronous Handshake)
 
Every vehicle crossing is negotiated in three steps, guaranteeing that **only one vehicle crosses at a time**:
 
1. **`subscribe`** — the vehicle joins the light's queue (`CAR_<id>` or `BUS_<id>`, weighted differently in the pressure calculation).
2. **`GRANT_PASS`** — the light authorizes the vehicle at the head of the queue to cross (issued during `GREEN` or `YELLOW`), recording a timestamp.
3. **`unsubscribe`** — the vehicle confirms the physical crossing; the light frees the slot and logs the crossing (car/bus, green/yellow).
If an authorized vehicle fails to confirm its crossing within `VEHICLE_TIMEOUT` seconds, the light forcibly removes it from the queue and frees the slot for the next one — preventing deadlocks caused by vehicles that never respond.
 
---
 
## 📡 Message Ontology
 
Every message body is **JSON**, sent over XMPP/SPADE performatives:
 
| Performative | `type` | Sender → Receiver | Description |
|---|---|---|---|
| `subscribe` | — | Vehicle → Traffic light | Request to join the queue |
| `inform` | `SUBSCRIBED` | Traffic light → Vehicle | Confirms queue position and current color |
| `inform` | `GRANT_PASS` | Traffic light → Vehicle | Authorizes the crossing |
| `unsubscribe` | — | Vehicle → Traffic light | Confirms the physical crossing |
| `inform` | `heartbeat` | Traffic light → Intermediary | Continuous telemetry (score, color, queue) — every 2 s |
| `inform` | `traffic_report` | Traffic light → Intermediary | Aggregated statistics (crossings, bonuses) — every 10 s |
| `inform` | `flow` | Traffic light → Next light | Green-wave pressure bonus |
| `request` | `grant` / `deny` | Intermediary → Traffic light | Arbitration decision |
| `inform` | — | Traffic light → Regularizer | Raw state (color + queues) — every 2 s |
| `inform` | — | Regularizer → External UI | Aggregated snapshot of the whole map — every 1 s |
| `request` | `map_update` | External map manager → Intermediary | Dynamic network reconfiguration *(stub)* |
 
<details>
<summary>Message examples (click to expand)</summary>
**Heartbeat (Traffic light → Intermediary)**
```json
{"type": "heartbeat", "score": 45.5, "direction": "NORTH", "current_color": "RED", "waiting": 3}
```
 
**Green wave (Traffic light A → Traffic light B)**
```json
{"type": "flow", "value": 3}
```
 
**Statistics report (Traffic light → Intermediary)**
```json
{
  "type": "traffic_report",
  "waiting_pressure": 3,
  "waiting_count": 3,
  "wait_bonus": 6,
  "passed_green_cars": 10,
  "passed_green_buses": 2,
  "passed_yellow_cars": 1,
  "passed_yellow_buses": 0,
  "passed_red": 0
}
```
</details>
---
 
## 🗺️ The City Map
 
The network topology is **never hand-coded** — it's entirely derived from a 32×32 matrix (`config.MATRIZ_MANUAL`) drawn with Unicode characters, through the parser in `main.py`:
 
1. **Intersection detection** — crossing cells (`╬ ╦ ╩ ╠ ╣`) are grouped into clusters using a breadth-first search (BFS), forming one logical intersection per cluster.
2. **Direction detection** — for each traffic-light cell (`S`), the parser scans all four cardinal directions for the nearest arrow (`→ ← ↑ ↓`), without crossing another light, to infer the flow direction.
3. **Grouping** — every light is assigned to group **A** (EAST/WEST traffic) or **B** (NORTH/SOUTH traffic), used for per-intersection arbitration.
4. **Chaining (green wave)** — the next light along the same flow direction is located automatically and linked as `next_light`.
5. **Intersection assignment** — each light is associated with the intersection cluster ahead of it (in the direction of traffic), determining which `IntermediaryAgent` it belongs to.
> Special boundary arrows (`⬐ ⬏ ⬎ ⬑ ↰ ↱ ↲ ↳`) mark entry/exit points of the grid and are not used for direction detection. Other letters (`K`, `V`, `Q`, `N`, `C`, `R`, `M`, `E`, `H`, `F`, `T`, `L`, `U`, `1`, `2`...) represent city blocks and points of interest reserved for other course teams (buildings, zones, etc.) and are not interpreted by this subsystem.
 
This means **redrawing the map is enough** to generate a completely new traffic network, with no code changes required.
 
---
 
## 📁 Project Structure
 
```
.
├── main.py                  # Map parser + bootstrap for every agent
├── config.py                # Topology (MATRIZ_MANUAL), timings, JIDs, and external integrations
├── intermediary_agent.py    # Per-intersection arbiter — pressure arbitration ($\Delta P$)
├── traffic_light_agent.py   # Traffic light FSM, heuristic score, and vehicle handshake
├── regularizer_agent.py     # State aggregator — bridge to the external UI
└── README.md
```
 
---
 
## 🚀 Installation & Running
 
### 1. XMPP Server
 
The system communicates over **XMPP** and uses automatic registration (`auto_register=True`), so manually creating users isn't required as long as the server allows in-band registration. It has been tested with both **Prosody** and **Openfire**.
 
**Prosody (Linux / WSL):**
```bash
sudo apt install prosody
sudo service prosody start
```
 
> In `config.py`, set `XMPP_DOMAIN` to your local XMPP server's address/domain.
 
### 2. Python Environment
 
**Linux / macOS / WSL:**
```bash
python3 -m venv .venv
source .venv/bin/activate
pip install spade
```
 
**Windows (PowerShell):**
```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install spade
```
 
**Windows (CMD):**
```cmd
python -m venv .venv
call .\.venv\Scripts\activate.bat
pip install spade
```
 
### 3. Run the Simulation
 
```bash
python3 main.py     # Linux / macOS / WSL
python main.py       # Windows
```
 
By default the simulation runs for 120 seconds (configurable in `main.py`), printing the detected topology, arbitration decisions, and each light's live state to the terminal.
 
---
 
## ⚙️ Configuration (`config.py`)
 
| Parameter | Description | Default |
|---|---|---|
| `GREEN_TIME` / `YELLOW_TIME` / `RED_TIME` | Base duration of each phase (s) | `8` / `3` / `8` |
| `TRANSITION_TIME` | "All-red" safety interval (s) | `2` |
| `MIN_GREEN_TIME` | Minimum green time before a new switch is allowed (anti-Zeno) | `5` |
| `PRESSURE_MARGIN` | Hysteresis margin the red side must exceed to win | `5` |
| `WAVE_BONUS_MULTIPLIER` | Multiplier applied to the propagated green-wave bonus | `2` |
| `VEHICLE_TIMEOUT` | Time before an unresponsive authorized vehicle is forcibly removed (s) | `10` |
| `XMPP_DOMAIN` / `PASSWORD` | Local XMPP server address and password | — |
 
---
 
## 🔌 External Integration
 
The system was designed to connect with agents built by other teams in the course:
 
- **Autonomous vehicles** — already fully supported via the `subscribe` / `GRANT_PASS` / `unsubscribe` protocol described above.
- **Map management** — the `IntermediaryAgent` listens for `"type": "map_update"` messages to reconfigure the network dynamically *(stub, not yet implemented)*.
- **Graphical interface (UI)** — the `RegularizerAgent` already publishes `"type": "system_status"` with the aggregated state of the whole map for an external dashboard agent to consume.
---
 
## 🧰 Tech Stack
 
- **Python 3** (`asyncio`) — native asynchronous concurrency
- **[SPADE](https://spade-mas.readthedocs.io/)** — agent framework built on XMPP
- **XMPP** (Prosody / Openfire) — asynchronous message transport between agents
- **JSON** — message ontology
---
 
## 🎓 Academic Context
 
Built for a **Multi-Agent Systems (MAS)** university course, with a focus on distributed coordination, resource-based negotiation, deadlock/livelock prevention, and asynchronous communication between autonomous agents.
 
**Author:** `<your name>` — feel free to fill this in with your name, institution, and a LinkedIn/portfolio link.