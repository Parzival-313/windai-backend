import os
from dotenv import load_dotenv
load_dotenv()
from fastapi import APIRouter, HTTPException
from fastapi.responses import StreamingResponse
from pydantic import BaseModel
from google import genai

router = APIRouter(prefix="/chat", tags=["chat"])
client = genai.Client(api_key=os.getenv("GEMINI_API_KEY"))
MODELS = ["gemini-3.5-flash", "gemini-3.7-flash", "gemini-3.5-flash-lite"]

class Message(BaseModel):
    role: str      # "user" or "assistant"
    content: str

class ChatRequest(BaseModel):
    messages: list[Message]

@router.post("")
def chat(body: ChatRequest):
    contents = [
        {"role": "model" if m.role == "assistant" else "user",
         "parts": [{"text": m.content}]}
        for m in body.messages
    ]
    for model in MODELS:
        try:
            stream = client.models.generate_content_stream(model=model, contents=contents)
            first = next(stream)  # fails here if the model is busy
        except Exception as e:
            if "503" in str(e) or "429" in str(e):
                continue
            raise HTTPException(500, str(e))

        def gen(first=first, stream=stream):
            yield first.text or ""
            for chunk in stream:
                yield chunk.text or ""
        return StreamingResponse(gen(), media_type="text/plain")

    raise HTTPException(503, "All models are busy, try again later")