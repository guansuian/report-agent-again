"""模拟用户通过普通聊天输入框发送剧本原文。"""

from langchain_core.messages import HumanMessage


def user_reply(step, card):
    text = step["user"]
    if card is None:
        return HumanMessage(content=text)

    # 与前端聊天输入框一致，文字回复通过 request_id 关联当前追问。
    response = {
        "version": 1,
        "kind": "human_input_response",
        "source": card["source"],
        "request_id": card["request_id"],
        "response_kind": "text",
        "value": text,
    }
    return HumanMessage(content=text, additional_kwargs={"human_input_response": response})
