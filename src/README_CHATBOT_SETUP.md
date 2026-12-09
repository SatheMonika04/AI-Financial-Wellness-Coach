# MoneyMind Financial Chatbot — integration steps

This patch adds an authenticated floating financial chatbot using Gemini 2.5 Flash.

## 1. Backend dependency and environment

Add this line to `requirements.txt`:

```text
google-genai
```

Add these values to your private backend `.env` (do not commit the key):

```env
GEMINI_API_KEY=your_gemini_api_key
GEMINI_MODEL=gemini-2.5-flash
```

Install the dependency in your existing virtual environment:

```powershell
.\venv\Scripts\python.exe -m pip install google-genai
```

## 2. Register the API router

In `src/main.py`, add:

```python
from src.api.chat import router as chat_router
```

Then with the other `app.include_router(...)` calls add:

```python
app.include_router(chat_router)
```

## 3. Add the floating widget

In `src/layouts/AppLayout.tsx`, add this import:

```tsx
import { FinancialChatWidget } from "@/components/chat/FinancialChatWidget";
```

Then render it once inside the outer layout, after `</SidebarInset>` and before the closing `</div>`:

```tsx
<FinancialChatWidget />
```

The widget is intentionally only mounted in the authenticated app layout. It uses the existing API client, which sends the session cookie with `credentials: "include"`.

## 4. Start and verify

Run the backend and frontend in their usual terminals. After logging in, open the floating chat button and ask:

- "Where is most of my money going?"
- "How much did I save this month?"
- "What are my biggest expenses?"
- "Am I close to any budget limits?"

The endpoint is `POST /api/chat`. It accepts `{ "message": "...", "period": "this_month" }`.

## Security and correctness notes

- The API uses the existing `current_user` dependency. The browser cannot send a user ID.
- All financial queries filter by the authenticated user's ID.
- Gemini receives a compact aggregate summary, not unrestricted database access or the raw transaction ledger.
- SQL/Python calculates the figures; Gemini only explains the verified summary.
- The Gemini key belongs only in the backend environment, never in Vite variables or browser code.
- This is an initial MVP. The period selector is explicit; date-range extraction, conversation persistence, streaming, rate limiting, and richer chart cards are future enhancements.
