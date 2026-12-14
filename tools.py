"""OpenAI function tools and their local SQLite implementations."""
import json
from db import create_order as db_create_order
from db import get_product as db_get_product
from db import search_products as db_search_products

TOOLS = [
    {"type": "function", "function": {
        "name": "search_products",
        "description": "جست‌وجوی محصولات فروشگاه؛ قیمت و موجودی را فقط از نتیجه بخوان.",
        "parameters": {"type": "object", "properties": {
            "query": {"type": "string", "description": "نام یا موضوع محصول"}
        }, "required": ["query"], "additionalProperties": False},
    }},
    {"type": "function", "function": {
        "name": "get_product",
        "description": "دریافت اطلاعات کامل یک محصول با شناسه آن.",
        "parameters": {"type": "object", "properties": {
            "product_id": {"type": "integer"}
        }, "required": ["product_id"], "additionalProperties": False},
    }},
    {"type": "function", "function": {
        "name": "create_order",
        "description": "ثبت سفارش پس از تأیید صریح مشتری و دریافت همه اطلاعات لازم.",
        "parameters": {"type": "object", "properties": {
            "user_id": {"type": "string"}, "product_id": {"type": "integer"},
            "qty": {"type": "integer"}, "customer_name": {"type": "string"},
            "phone": {"type": "string"}, "address": {"type": "string"}
        }, "required": ["user_id", "product_id", "qty", "customer_name", "phone", "address"],
           "additionalProperties": False},
    }},
    {"type": "function", "function": {
        "name": "handoff_to_human",
        "description": "درخواست مشتری برای صحبت با اپراتور/پشتیبان یا نیاز به رسیدگی انسانی.",
        "parameters": {"type": "object", "properties": {
            "user_id": {"type": "string"}, "reason": {"type": "string"}
        }, "required": ["user_id", "reason"], "additionalProperties": False},
    }},
]


def search_products(query: str) -> list[dict]:
    return db_search_products(query)


def get_product(product_id: int) -> dict | None:
    return db_get_product(product_id)


def create_order(user_id, product_id, qty, customer_name, phone, address) -> dict:
    result = db_create_order(user_id, product_id, qty, customer_name, phone, address)
    result["payment_link"] = f"https://example.com/pay/{result['order_id']}"
    return result


def handoff_to_human(user_id, reason) -> str:
    # MVP placeholder: no operator inbox/notification is configured yet.
    return "درخواست شما برای ارتباط با پشتیبان دریافت شد. در حال حاضر اتصال مستقیم به اپراتور فعال نیست."


def execute_tool(name: str, arguments: dict, user_id: str):
    """Dispatch a model tool call; never evaluate model-provided code."""
    if name == "search_products":
        return search_products(**arguments)
    if name == "get_product":
        return get_product(**arguments)
    if name == "create_order":
        arguments["user_id"] = str(user_id)
        return create_order(**arguments)
    if name == "handoff_to_human":
        arguments["user_id"] = str(user_id)
        return handoff_to_human(**arguments)
    raise ValueError(f"Unknown tool: {name}")


def tool_result_json(name: str, arguments: dict, user_id: str) -> str:
    try:
        return json.dumps(execute_tool(name, arguments, user_id), ensure_ascii=False)
    except (ValueError, TypeError) as exc:
        return json.dumps({"error": str(exc)}, ensure_ascii=False)
