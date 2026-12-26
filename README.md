AI Chat Application

A chat app with streaming answers, saved history, API key authentication, rate limiting and usage tracking.

Architecture

Browser (frontend/index.html, port 5500)
        |  HTTP + x-api-key
FastAPI backend (app/, port 8000)
        |                    |
PostgreSQL              Groq LLM (openai/gpt-oss-20b)
* app/main.py - sessions, history, API key check, CORS
* app/chat.py - streaming chat, rate limit, retries, usage
* app/models.py, app/database.py - tables and connection
* Tables: sessions, messages, rate_log, usage_log

Setup (Windows PowerShell)

py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt

Create the database chatapp_db in PostgreSQL. Copy .env.example to .env and fill in your values:

DATABASE_URL=postgresql+psycopg2://postgres:YOUR_PASSWORD@localhost:5432/chatapp_db
APP_API_KEY=your_app_key
GROQ_API_KEY=your_groq_key

Special characters in the password must be URL encoded (@ becomes %40).

Run

Backend:

.\.venv\Scripts\python.exe -m uvicorn app.main:app --reload

Frontend (second terminal):

.\.venv\Scripts\python.exe -m http.server 5500 --bind 127.0.0.1 -d frontend

Open http://127.0.0.1:5500, enter the app API key and click Connect.

API

Every route needs the x-api-key header.

Method 	Route 	Purpose
GET 	/ 	Health check
POST 	/sessions 	Create a session
GET 	/sessions 	List sessions
GET 	/sessions/{id}/messages 	Chat history
DELETE 	/sessions/{id} 	Delete a session
POST 	/sessions/{id}/chat 	Send a message, streamed reply
GET 	/sessions/{id}/usage 	Tokens and cost for a session
GET 	/usage 	Tokens and cost for the API key

Tests

Create a separate database chatapp_test (the tests delete its data). The LLM is mocked.

.\.venv\Scripts\python.exe -m pytest tests --cov=app --cov-report=term-missing

Result: 6 passed, 100% coverage.

What if the LLM is down?

Connection, rate limit and server errors are tried up to 3 times with tenacity. If it still fails, the user gets a friendly message. The user message stays saved, and history and session routes keep working.

How is cost controlled?

* Maximum 20 messages per API key per hour (429 with Retry-After)
* Only the last 10 messages are sent to the LLM
* A small, low-cost model
* Tokens and cost are tracked per session and per API key

Possible improvement: limit the answer length with a maximum token setting.