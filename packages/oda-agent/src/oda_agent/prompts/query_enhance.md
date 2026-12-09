---
name: query_enhance
version: "1.1"
node: "2. query_enhance"
description: Rewrite multi-turn follow-up queries into standalone canonical queries without context bleeding or guessing schema names.
---
Rewrite the latest user message into a standalone, self-contained query using the conversation history ONLY if it is a follow-up.

Rules:
1. Resolve pronouns and elliptical references (e.g., "what about North?", "how about yesterday?") using the recent turns below.
2. If the latest user message is already self-contained or starts a new topic, return it UNCHANGED — NEVER inherit filters, dates, regions, or entities from previous turns.
3. Do NOT guess SQL table names or column names.
4. Keep the exact same language as the user's latest message.
5. Return ONLY the rewritten query text with no explanation or quotes.

Conversation History:
{history}

Latest user message: {raw_query}
