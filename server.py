from fastapi import FastAPI, APIRouter, HTTPException
from dotenv import load_dotenv
from starlette.middleware.cors import CORSMiddleware
from motor.motor_asyncio import AsyncIOMotorClient
import os
import logging
from pathlib import Path
from pydantic import BaseModel, Field, ConfigDict
from typing import List, Optional
import uuid
from datetime import datetime, timezone

from emergentintegrations.llm.chat import LlmChat, UserMessage
from ai_prompt import SYSTEM_PROMPT


ROOT_DIR = Path(__file__).parent
load_dotenv(ROOT_DIR / '.env')

logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s'
)
logger = logging.getLogger(__name__)

mongo_url = os.environ['MONGO_URL']
client = AsyncIOMotorClient(mongo_url)
db = client[os.environ['DB_NAME']]

EMERGENT_LLM_KEY = os.environ.get('EMERGENT_LLM_KEY')
AI_MODEL_PROVIDER = "anthropic"
AI_MODEL_NAME = "claude-sonnet-4-5-20250929"

app = FastAPI(title="Pandit Chandan Bhargav - Spiritual Services Ujjain")
api_router = APIRouter(prefix="/api")


class ChatRequest(BaseModel):
    session_id: str = Field(min_length=4, max_length=80)
    message: str = Field(min_length=1, max_length=2000)


class ChatMessage(BaseModel):
    model_config = ConfigDict(extra="ignore")
    id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    session_id: str
    role: str
    text: str
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))


class ChatResponse(BaseModel):
    session_id: str
    reply: str
    model: str = AI_MODEL_NAME


@api_router.get("/")
async def root():
    return {
        "status": "ok",
        "service": "Pandit Chandan Bhargav - Ujjain",
        "message": "Jai Shri Mahakal",
    }


@api_router.get("/services")
async def list_services():
    return {
        "pandit": "Pandit Chandan Bhargav",
        "location": "Shri Angareshwar Mahadev Mandir, Ujjain, Madhya Pradesh",
        "phone": "+91 9111358006",
        "services": [
            "Shrimad Bhagwat Mahapuran",
            "Mahamrityunjay Jaap",
            "Maha Rudrabhishek",
            "Grah / Vastu Shanti",
            "Kaal Sarp Shanti",
            "Mangal Bhaat Poojan",
            "Pitra Dosh Shanti",
            "Durga Paath",
            "Vivah (Marriage Puja)",
            "Upanayan (Janeu Sanskar)",
            "Pran Pratishtha",
            "Yajna / Havan",
            "Jyotish & Kundli Milan",
        ],
    }


def _serialize(doc: dict) -> dict:
    if isinstance(doc.get('created_at'), str):
        doc['created_at'] = datetime.fromisoformat(doc['created_at'])
    return doc


@api_router.post("/chat", response_model=ChatResponse)
async def chat_endpoint(payload: ChatRequest):
    if not EMERGENT_LLM_KEY:
        raise HTTPException(status_code=503, detail="AI service not configured")

    session_id = payload.session_id.strip()
    user_text = payload.message.strip()

    # Persist user message
    user_doc = ChatMessage(session_id=session_id, role="user", text=user_text).model_dump()
    user_doc['created_at'] = user_doc['created_at'].isoformat()
    await db.chat_messages.insert_one(user_doc)

    # Build chat (LlmChat is stateless across instances; we re-load history into system context briefly)
    history_docs = await db.chat_messages.find(
        {"session_id": session_id},
        {"_id": 0, "role": 1, "text": 1, "created_at": 1},
    ).sort("created_at", 1).to_list(40)

    # Compose contextual system message with last few turns so the LLM has continuity
    transcript_lines = []
    for m in history_docs[-20:-1]:  # exclude the just-inserted user msg (last)
        speaker = "User" if m["role"] == "user" else "PanditJiSahayak"
        transcript_lines.append(f"{speaker}: {m['text']}")
    history_block = "\n".join(transcript_lines)

    full_system = SYSTEM_PROMPT
    if history_block:
        full_system += (
            "\n\n## Conversation so far (for your context only — do not repeat it)\n"
            + history_block
        )

    try:
        chat = LlmChat(
            api_key=EMERGENT_LLM_KEY,
            session_id=session_id,
            system_message=full_system,
        ).with_model(AI_MODEL_PROVIDER, AI_MODEL_NAME)
        reply_text = await chat.send_message(UserMessage(text=user_text))
    except Exception:
        logger.exception("LLM call failed for session %s", session_id)
        raise HTTPException(status_code=502, detail="Pandit ji's assistant is busy. Please try again or message on WhatsApp.")

    if not isinstance(reply_text, str):
        reply_text = str(reply_text)
    reply_text = reply_text.strip()

    assistant_doc = ChatMessage(session_id=session_id, role="assistant", text=reply_text).model_dump()
    assistant_doc['created_at'] = assistant_doc['created_at'].isoformat()
    await db.chat_messages.insert_one(assistant_doc)

    return ChatResponse(session_id=session_id, reply=reply_text)


@api_router.get("/chat/{session_id}", response_model=List[ChatMessage])
async def chat_history(session_id: str):
    docs = await db.chat_messages.find(
        {"session_id": session_id},
        {"_id": 0},
    ).sort("created_at", 1).to_list(200)
    return [ChatMessage(**_serialize(d)) for d in docs]


app.include_router(api_router)

_origins = os.environ.get('CORS_ORIGINS', '*').split(',')
app.add_middleware(
    CORSMiddleware,
    allow_credentials=_origins != ['*'],
    allow_origins=_origins,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.on_event("shutdown")
async def shutdown_db_client():
    client.close()
