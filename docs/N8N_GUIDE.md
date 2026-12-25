# n8n automation guide

n8n runs **on your own machine** (it is not part of the deployed API). The workflow
`docs/n8n/aeolus_daily_screening.workflow.json` logs in to the live AEOLUS API, runs the LangGraph
advisor (physics and ML-corrected yield, LCOE, NPV, IRR side by side) and sends a Telegram message.
The message always carries the "demo screening data, not bankable" disclaimer.

What it does not do: it has no fallbacks. If login fails, the advisor fails, or the advisor returns
no sites, the n8n execution stops with the error and **no message is sent**.

## 1. Run n8n

```bash
docker run -it --rm -p 5678:5678 \
  -e AEOLUS_BASE_URL=https://<your-render-url> \
  -e AEOLUS_EMAIL=<admin email> \
  -e AEOLUS_PASSWORD=<admin password> \
  -e TELEGRAM_CHAT_ID=<your chat id> \
  -e N8N_BLOCK_ENV_ACCESS_IN_NODE=false \
  -v n8n_data:/home/node/.n8n docker.n8n.io/n8nio/n8n
```

(or `npx n8n` with the same variables exported). The credentials stay in the environment of your
machine; the workflow file contains none.

## 2. Telegram bot

1. In Telegram open `@BotFather`, send `/newbot`, copy the token.
2. Send any message to your bot, then open `https://api.telegram.org/bot<TOKEN>/getUpdates` and read
   `chat.id`; that is `TELEGRAM_CHAT_ID`.
3. In n8n: Credentials, New, "Telegram API", paste the token.

## 3. Import and test

1. n8n, Workflows, Import from file, choose `aeolus_daily_screening.workflow.json`.
2. Open the "Send to Telegram" node and pick the credential from step 2.
3. Click "Manual test run" then "Execute workflow". You should get one message with a ranked list.
4. If it says "Advisor returned no sites", run `python -m app.cli seed-sites` against the API's
   database first.
5. Activate the workflow to enable the daily 07:00 schedule (set the n8n timezone to
   Asia/Dhaka in n8n settings; the cron uses the n8n instance timezone).

## 4. For the submission form

- Workflow engine: n8n (self-hosted, local), one workflow, schedule + manual trigger.
- Nodes: Schedule/Manual trigger, HTTP Request (login), HTTP Request (advisor), Code, Telegram.
- It calls the same `/api/v1/advisor` endpoint the web app uses; the LLM report inside it runs on
  Groq. n8n itself uses no LLM.
- Be accurate: this is a notification workflow. Do not describe it as an AI agent.
