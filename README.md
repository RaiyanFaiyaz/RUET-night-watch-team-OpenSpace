# Night Watch
### Real-Time Banking Fraud Detection Engine

**RUET CSE Fest 2K27 — Byte City AI Hackathon | Mission 01**

**Team:** OpenSpace

**Live Deployment:** https://ruet-night-watch-team-openspace.onrender.com/  
**GitHub Repository:** https://github.com/RaiyanFaiyaz/RUET-night-watch-team-OpenSpace

---

## 1. Project Overview

Night Watch is a lightweight, real-time banking fraud detection service developed for the Byte City AI Hackathon at RUET CSE Fest 2K27.

The system processes incoming banking events, evaluates transactions against configurable natural-language fraud detection rules, and produces structured decisions. It is designed to handle concurrent requests, duplicate event deliveries, out-of-order events, and independent banking sessions while maintaining consistent transaction and ledger state.

Rather than relying on a machine learning model or an external fraud detection API, Night Watch implements a rule-based decision engine that translates English-language rules into executable conditions.

The service is built using Python 3.11 and its standard library, keeping the runtime lightweight, dependency-free, and suitable for containerized deployment.

## 2. Technology Stack

| Category | Technology / Tool | Purpose |
|---|---|---|
| Programming Language | Python 3.11 | Core application and decision engine |
| HTTP Server | Python `http.server` | Handles incoming HTTP requests |
| Concurrency | Python `threading` | Handles simultaneous requests and event processing |
| Data Format | JSON | Event input, configuration, and API responses |
| Rule Processing | Custom Python rule compiler and evaluator | Converts natural-language rules into executable conditions |
| Containerization | Docker | Packages the application and its runtime |
| Deployment Platform | Render | Hosts the live web service |
| Source Control | Git and GitHub | Version control and repository hosting |
| Availability Monitoring | UptimeRobot | Periodically checks the health endpoint |
| Testing | Python `unittest` | Automated testing of application behaviour |
| Integration Testing | Custom Python replay script | Replays the official Night 0 scenario against the service |

### Development and AI Assistance

The project was developed with assistance from the following AI tools:

- **Google Antigravity:** AI-assisted development environment used during implementation.
- **Claude:** Used as an AI-assisted development and problem-solving tool.
- **ChatGPT:** Used for technical guidance, code assistance, debugging, and reviewing implementation decisions.

These tools supported the development process. They are not runtime dependencies, and the deployed application does not require calls to an external AI API.

---

## 3. System Architecture

Night Watch follows a modular, event-driven architecture. Incoming events are received through an HTTP interface, validated, routed to their corresponding sessions, processed in sequence, and evaluated by the rule engine.

### High-Level Processing Flow

```text
             Incoming JSON Event
                     |
                     v
              HTTP Server
                     |
                     v
             Event Validation
                     |
                     v
             Session Manager
                     |
                     v
          Sequence & Concurrency
                 Handler
                     |
                     v
              Event Engine
                     |
            +--------+--------+
            |                 |
            v                 v
       Rule Compiler     Feature Engine
            |                 |
            v                 |
       Compiled Rules         |
            |                 |
            +--------+--------+
                     |
                     v
              Rule Evaluator
                     |
                     v
             Decision & Actions
                     |
                     v
              Ledger Updates
                     |
                     v
              JSON Response
```

### Core Components

**1. HTTP Server**

Provides the external interface through which banking events are received and processed. It exposes health-check and decision endpoints.

**2. Event Validation**

Validates the incoming JSON structure, required fields, event types, timestamps, and data types before processing.

**3. Session Manager**

Maintains independent state for each banking session, including account information, balances, transaction history, rulesets, and other session-related data.

**4. Sequence and Concurrency Handler**

Coordinates event processing using sequence numbers, synchronization, duplicate detection, and gap timeouts. It helps maintain consistent processing when requests arrive concurrently or out of order.

**5. Rule Compiler**

Translates supported English-language fraud rules into structured, executable conditions. It also handles rule priorities, decisions, fraud reasons, and associated actions.

**6. Feature Engine**

Computes transaction-related features using previous events and historical information within specified time windows.

**7. Rule Evaluator**

Evaluates compiled rule conditions against the facts and features associated with an event.

**8. Decision and Ledger Engine**

Applies the resulting decision and performs the corresponding financial operations, including balance updates and handling held transactions.

---

## 4. Project Structure

```text
RUET-night-watch-team-OpenSpace/
│
├── night_watch/
│   ├── __init__.py
│   ├── __main__.py
│   ├── server.py
│   ├── engine.py
│   ├── compiler.py
│   ├── evaluator.py
│   ├── features.py
│   ├── keywords.py
│   ├── validation.py
│   ├── test_night_watch.py
│   │
│   └── fixtures/
│       └── Night_Watch_Night_0.json
│
├── tools/
│   ├── replay.py
│   └── Night_Watch_Night_0.json
│
├── Dockerfile
└── README.md
```

### Module Responsibilities

| File | Description |
|---|---|
| `server.py` | HTTP server, request handling, and API endpoints |
| `engine.py` | Main event-processing engine, session management, sequencing, and ledger operations |
| `compiler.py` | Compiles natural-language rules into structured conditions |
| `evaluator.py` | Evaluates compiled rules against event facts and features |
| `features.py` | Computes historical and time-window-based transaction features |
| `keywords.py` | Defines supported rule-language keywords, facts, and mappings |
| `validation.py` | Validates event structures, required fields, and data types |
| `test_night_watch.py` | Automated test suite for core functionality and edge cases |
| `tools/replay.py` | Replays the official Night 0 scenario against a running service |
| `Dockerfile` | Defines the container environment and application startup command |

---

## 5. Core System Design

### 5.1 Natural-Language Rule Engine

One of the main components of Night Watch is its custom rule compiler.

Fraud detection rules are provided in English rather than requiring users to write code. The compiler parses supported rule statements and translates them into structured conditions that the evaluator can execute.

The rule engine supports:

- Conditions involving supported event facts and transaction features.
- Logical operators and grouped conditions.
- Rule priorities and deterministic ordering.
- Enabled and disabled rules.
- Configurable default decisions.
- Fraud reason classifications.
- Freeze and stop-checking actions.
- Runtime ruleset updates.

Rules are evaluated according to their configured priority, with deterministic tie-breaking.

### 5.2 Event Sequencing and Out-of-Order Handling

Events may arrive in a different order from their assigned sequence numbers.

Night Watch uses sequence numbers to determine the correct processing order. When a future event arrives before an expected event, the engine waits for the missing sequence until the configured gap timeout is reached.

This allows the system to handle delayed deliveries without waiting indefinitely.

### 5.3 Concurrency and Idempotency

The service is designed to handle multiple requests arriving simultaneously.

Important behaviours include:

- Synchronization around shared session state.
- Handling concurrent duplicate requests.
- Returning previously stored results for identical processed events.
- Detecting conflicting payloads associated with an already-used sequence number.
- Rejecting stale events that arrive after their sequence has already been skipped.

These mechanisms help prevent repeated deliveries from causing unintended repeated processing.

### 5.4 Session Isolation

Each banking session maintains its own state.

This includes:

- Account balances.
- Customer and account information.
- Transaction history.
- Active fraud detection rules.
- Held transactions.
- Account freeze status.
- Session-specific processing information.

Events belonging to one session are processed independently of other sessions.

### 5.5 Financial Ledger and Transaction Handling

The engine maintains account balances and applies financial changes according to transaction outcomes and applicable actions.

Supported processing includes:

- Incoming money credits.
- Outgoing transaction processing.
- Internal transfers.
- Transaction holds.
- Hold releases and captures.
- Analyst verdict processing.
- Account freezing.
- Balance and transaction-state updates.

The ledger is maintained as part of the session's in-memory state.

---

## 6. API Specification

The service exposes two primary HTTP endpoints.

### Health Check

**Endpoint:** `GET /health`

Checks whether the service is running.

Example response:

```json
{
  "status": "ok"
}
```

**Expected status:** `200 OK`

### Event Decision

**Endpoint:** `POST /decide`

Accepts a banking event in JSON format and returns the corresponding processing result.

**Content-Type:** `application/json`

Example request structure:

```json
{
  "session_id": "SESSION-001",
  "seq": 1,
  "received_at": "2026-12-10T22:30:00+06:00",
  "ts": "2026-12-10T22:30:00+06:00",
  "type": "SESSION_START",
  "config": {
    "night_start": "2026-12-10T22:30:00+06:00",
    "night_end": "2026-12-11T04:00:00+06:00",
    "gap_timeout_ms": 1500,
    "hold_capacity_per_hour": 5,
    "accounts": [],
    "rules": {}
  }
}
```

The example illustrates the general event envelope. Actual account and rules configuration must follow the official hackathon specification.

### HTTP Status Codes

| Status Code | Meaning |
|---|---|
| `200` | Request processed successfully |
| `400` | Invalid request or event data |
| `404` | Endpoint not found |
| `409` | Conflicting duplicate or stale sequence |
| `422` | Rule compilation or processing validation failure |
| `500` | Unexpected internal server error |

---

## 7. Testing and Verification

Testing was performed at both the unit and integration levels.

### Unit Testing

The project includes automated tests covering:

- Natural-language rule compilation.
- Rule evaluation and logical conditions.
- Strict data-type validation.
- Missing facts and unknown fields.
- Historical feature calculations.
- Time-window boundaries.
- Concurrent duplicate requests.
- Out-of-order event processing.
- Sequence gaps and timeout handling.
- Session isolation and ledger behaviour.
- Transaction holds and analyst verdicts.
- Error handling and HTTP response semantics.

Run the test suite:

```bash
python -m unittest night_watch.test_night_watch -v
```

**Verified local test result:** 14 tests passed.

### Night 0 Integration Replay

A replay utility is included to test the service against the official Night 0 scenario.

The script:

1. Checks the service health endpoint.
2. Creates a fresh session identifier.
3. Sends the supplied Night 0 events.
4. Reproduces the specified out-of-order delivery pattern using concurrent requests.
5. Compares returned HTTP status codes and expected response fields.

Run the replay against a local instance:

```bash
python tools/replay.py http://localhost:8080
```

Run it against the deployed service:

```bash
python tools/replay.py https://ruet-night-watch-team-openspace.onrender.com
```

A successful replay concludes with:

```text
ALL MATCH
```

---

## 8. Deployment and Infrastructure

### Deployment Platform: Render

Night Watch is deployed as a Docker-based Web Service on Render.

**Deployment URL:**

https://ruet-night-watch-team-openspace.onrender.com/

### Containerization: Docker

The project uses a lightweight Python 3.11 slim image.

Current Dockerfile:

```dockerfile
FROM python:3.11-slim

WORKDIR /app
COPY night_watch ./night_watch

ENV HOST=0.0.0.0
ENV PORT=8080
ENV PYTHONUNBUFFERED=1

EXPOSE 8080
CMD ["python", "-m", "night_watch"]
```

The container:

- Uses Python 3.11 slim as its base image.
- Sets `/app` as the working directory.
- Copies the application package into the image.
- Configures the host and port through environment variables.
- Starts the service using the Python module entry point.

### Render Configuration

| Setting | Configuration |
|---|---|
| Service Type | Web Service |
| Runtime | Docker |
| Source | GitHub repository |
| Dockerfile | Repository root |
| Health Check Path | `/health` |
| Instance Count | 1 |
| Application Port | `8080` by default |

The application reads the `PORT` environment variable, allowing it to use the port supplied by the hosting platform.

### Availability Monitoring: UptimeRobot

UptimeRobot is configured to periodically send requests to the service's `/health` endpoint.

The monitoring interval is five minutes.

This provides an external availability check and helps identify when the deployed service is not responding.

### Deployment Considerations

The application currently maintains session and ledger information in memory rather than using a persistent database.

As a result:

- The deployment is configured to run as a single instance.
- Scaling horizontally would create separate, unsynchronized application states.
- Restarting or redeploying the service clears its in-memory session data.
- Render free instances may sleep after periods of inactivity.

The current architecture prioritizes lightweight deployment and the single-instance execution model used for the hackathon.

---

## 9. Local Setup

### Requirements

- Python 3.11 or later
- Git (optional)

No external Python packages are required.

### Clone the Repository

```bash
git clone https://github.com/RaiyanFaiyaz/RUET-night-watch-team-OpenSpace.git

cd RUET-night-watch-team-OpenSpace
```

### Start the Server

```bash
python -m night_watch
```

The server runs at:

```text
http://localhost:8080
```

### Configure Host and Port

```bash
HOST=0.0.0.0 PORT=8080 python -m night_watch
```

### Verify the Server

Open:

```text
http://localhost:8080/health
```

### Run Tests

```bash
python -m unittest night_watch.test_night_watch -v
```

---

## 10. Design Decisions and Constraints

| Design Decision | Reason |
|---|---|
| Python standard library | Keeps the application lightweight and avoids external runtime dependencies |
| Custom rule compiler | Allows supported English-language fraud rules to be evaluated without external AI API calls |
| Modular architecture | Separates validation, compilation, evaluation, event processing, and ledger responsibilities |
| In-memory session state | Keeps session processing lightweight for the single-instance deployment |
| Sequence-based processing | Handles delayed and out-of-order event deliveries |
| Thread synchronization | Protects shared state during concurrent requests |
| Idempotent event handling | Prevents repeated deliveries from repeating completed processing |
| Docker deployment | Provides a consistent application runtime |
| Render hosting | Makes the service accessible through a public HTTPS endpoint |
| UptimeRobot monitoring | Provides periodic external health checks |

### Current Limitations

- Session and ledger state are in memory and are not persisted across restarts.
- The application is designed for a single running instance.
- The rule compiler supports the specified rule language rather than unrestricted natural language.
- The service does not rely on an external machine learning model or AI API at runtime.

---

## 11. Development Workflow

The project was developed using a combination of conventional software engineering tools and AI-assisted development.

**Development tools:**
- Python 3.11
- Git and GitHub
- Google Antigravity
- Claude
- ChatGPT

**Implementation workflow:**
1. Review the hackathon problem statement and rule-language specification.
2. Design the event-processing architecture and modular application structure.
3. Implement event validation, rule compilation, and rule evaluation.
4. Develop session management, sequencing, concurrency handling, and ledger operations.
5. Test individual components and edge cases.
6. Replay the official Night 0 scenario locally.
7. Containerize the application using Docker.
8. Deploy the service on Render.
9. Configure external health monitoring through UptimeRobot.

---

## 12. Team Information

**Team Name:** OpenSpace  
**Project Name:** Night Watch  
**Competition:** RUET CSE Fest 2K27 — Byte City AI Hackathon  
**Mission:** 01

**GitHub Repository:**  
https://github.com/RaiyanFaiyaz/RUET-night-watch-team-OpenSpace

**Live Application:**  
https://ruet-night-watch-team-openspace.onrender.com/

---

*Night Watch — Real-time banking fraud detection through configurable rules, consistent event processing, and session-aware financial state management.*
