"""Async OpenAI chat-completions loop with local function tools."""
import json
import os
from pathlib import Path

from dotenv import load_dotenv
from openai import AsyncOpenAI

from db import get_history, log_message
from prompts import SYSTEM_PROMPT
from tools import TOOLS, tool_result_json

load_dotenv(Path(__file__).with_name(".env"))
_OPENAI_CLIENT = None


def _client():
    global _OPENAI_CLIENT
    api_key = os.getenv("OPENAI_API_KEY")
    if not api_key:
        raise RuntimeError("OPENAI_API_KEY تنظیم نشده است.")
    if _OPENAI_CLIENT is None:
        _OPENAI_CLIENT = AsyncOpenAI(
            api_key=api_key,
            base_url=os.getenv("OPENAI_BASE_URL", "https://api.avalai.ir/v1"),
        )
    return _OPENAI_CLIENT

async def make_caption(short_desc: str, shop_name: str) -> str:
    """Generate a Persian marketing caption for a channel product post."""
    system_prompt = (
        "تو یک کپیرایتر فروشگاهی هستی. از توضیح کوتاه کاربر، "
        "یک کپشن جذاب ۲-۳ خطی فارسی + ۵ تا ۸ هشتگ مرتبط فارسی و انگلیسی بساز. "
        "فقط متن کپشن و هشتگ‌ها را برگردان، بدون توضیح اضافه."
    )
    response = await _client().chat.completions.create(
        model=os.getenv("OPENAI_MODEL", "gpt-4o-mini"),
        messages=[
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": f"نام فروشگاه: {shop_name}\n{short_desc}"},
        ],
    )
    return response.choices[0].message.content or ""


async def chat(user_id, user_text) -> str:
    user_id = str(user_id)
    log_message(user_id, "user", user_text)
    shop_name = os.getenv("SHOP_NAME", "فروشگاه ما")
    messages = [{"role": "system", "content": SYSTEM_PROMPT.format(shop_name=shop_name)}]
    messages.extend(get_history(user_id))
    client = _client()

    for _ in range(8):
        response = await client.chat.completions.create(
            model=os.getenv("OPENAI_MODEL", "gpt-4o-mini"),
            messages=messages,
            tools=TOOLS,
            tool_choice="auto",
        )
        answer = response.choices[0].message
        if not answer.tool_calls:
            text = (answer.content or "متوجه نشدم؛ لطفاً پرسشتان را کمی روشن‌تر بیان کنید.").strip()
            log_message(user_id, "assistant", text)
            return text

        messages.append({
            "role": "assistant",
            "content": answer.content,
            "tool_calls": [call.model_dump(exclude_none=True) for call in answer.tool_calls],
        })
        for call in answer.tool_calls:
            try:
                arguments = json.loads(call.function.arguments or "{}")
                result = tool_result_json(call.function.name, arguments, user_id)
            except (json.JSONDecodeError, TypeError, ValueError) as exc:
                result = json.dumps({"error": f"ورودی ابزار معتبر نیست: {exc}"}, ensure_ascii=False)
            messages.append({
                "role": "tool", "tool_call_id": call.id, "content": result
            })

    fallback = "برای اطمینان، درخواست شما را به پشتیبان ارجاع می‌دهم."
    try:
        handoff = json.loads(tool_result_json(
            "handoff_to_human", {"reason": "گفت‌وگو به پاسخ مطمئن نرسید."}, user_id
        ))
        if isinstance(handoff, str):
            fallback = handoff
    except (TypeError, ValueError):
        pass
    log_message(user_id, "assistant", fallback)
    return fallback
