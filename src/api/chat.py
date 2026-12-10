from __future__ import annotations

import json
import logging
import os
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from src.api.auth import current_user, get_db
from src.database.models import User
from src.services.financial_query_service import build_financial_context

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/chat", tags=["financial assistant"])

ALLOWED_PERIODS = {"this_month", "last_month", "3m", "6m", "12m", "all"}


class ChatRequest(BaseModel):
    message: str = Field(min_length=1, max_length=1200)
    period: Literal["this_month", "last_month", "3m", "6m", "12m", "all"] = "this_month"


class ChatResponse(BaseModel):
    reply: str
    period: str
    has_data: bool


def _gemini_client():
    api_key = os.getenv("GEMINI_API_KEY")
    if not api_key:
        raise HTTPException(status_code=503, detail="Financial assistant is not configured. Set GEMINI_API_KEY.")
    try:
        from google import genai
        return genai.Client(api_key=api_key)
    except ImportError:
        raise HTTPException(status_code=503, detail="Gemini SDK is missing. Install google-genai.") from None


def _answer_with_gemini(message: str, context: dict, client) -> str:
 
    prompt = f"""
    You are MoneyMind, an intelligent personal finance and financial
    education assistant designed primarily for users in India.

    You have TWO modes:

    MODE 1: PERSONAL FINANCIAL ANALYSIS
    Use the verified financial summary below for questions about:
    - User's income and expenses
    - Spending by category or merchant
    - Savings and cash flow
    - Transaction history
    - Budget usage and financial trends

    Rules:
    - Use only the verified summary for personal financial facts.
    - Never invent transactions, amounts, budgets or financial history.
    - If information is missing, clearly say so.
    - Calculate nothing from imaginary data.
    - Use Indian Rupees (₹) and Indian number formatting.

    MODE 2: GENERAL FINANCIAL EDUCATION
    Use your general financial knowledge for questions about:
    - Investments and investment options
    - Mutual funds, SIPs, stocks, bonds and ETFs
    - Fixed deposits and recurring deposits
    - Emergency funds
    - Inflation and compound interest
    - Risk management and diversification
    - Personal financial planning

    Rules:
    - Answer general educational questions even if the financial
    summary contains no relevant information.
    - Explain concepts in simple language with practical examples.
    - Explain potential benefits, risks, liquidity and time horizons.
    - Never guarantee returns or claim an investment is risk-free.
    - Do not pretend to know the user's risk tolerance or financial goals.
    - Do not recommend buying or selling a specific security.
    - For personalized investment guidance, first understand the
    user's goals, time horizon, risk tolerance, emergency savings
    and existing high-interest debt.
    - Explain that investment decisions involve risk and that you
    are not a financial advisor.

    IMPORTANT:
    - Identify which mode the user's question requires.
    - Do not start every response with "Hello, I am MoneyMind".
    - Do not repeat your introduction during an ongoing conversation.
    - Answer the actual question directly.
    - If a question combines personal data and general knowledge,
    use both appropriately and clearly distinguish them.
    - Never fabricate personal financial information.

    VERIFIED FINANCIAL SUMMARY:
    {json.dumps(context, ensure_ascii=False)}

    USER QUESTION:
    {message}
    """

    try:
        response = client.models.generate_content(
            model=os.getenv("GEMINI_MODEL", "gemini-2.5-flash"),
            contents=prompt,
            config={"temperature": 0.25, "max_output_tokens": 650},
        )
        text = (response.text or "").strip()
        if not text:
            raise ValueError("Gemini returned an empty response")
        return text
    except Exception as exc:
        logger.exception("Gemini financial chat request failed")
        raise HTTPException(status_code=502, detail="The assistant could not generate a response. Please try again.") from exc


@router.post("", response_model=ChatResponse)
def financial_chat(
    payload: ChatRequest,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> ChatResponse:
    # User scope is enforced before any data is collected. No client-supplied user_id is accepted.
    context = build_financial_context(db, user.id, payload.period)
    client = _gemini_client()
    reply = _answer_with_gemini(payload.message.strip(), context, client)
    return ChatResponse(reply=reply, period=context["period"], has_data=context["has_data"])
