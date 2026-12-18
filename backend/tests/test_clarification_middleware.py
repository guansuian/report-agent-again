from types import SimpleNamespace

from core.agents.middlewares.clarification_middleware import ClarificationMiddleware


def test_top_level_options_and_form_fields_are_both_visible():
    args = {
        "question": "按哪项指标比较？",
        "options": ["监测量", "设备数"],
        "fields": [
            {"name": "metric", "label": "指标", "type": "select", "options": ["监测量", "设备数"]},
            {"name": "start_time", "label": "开始日期", "type": "date"},
        ],
    }
    request = SimpleNamespace(tool_call={"id": "mixed", "args": args})
    command = ClarificationMiddleware()._handle(request)
    message = command.update["messages"][0]
    card = message.artifact["human_input"]

    assert card["input_mode"] == "form"
    assert [option["value"] for option in card["options"]] == args["options"]
    assert [field["name"] for field in card["fields"]] == ["metric", "start_time"]
    assert [option["value"] for option in card["fields"][0]["options"]] == args["options"]
    assert message.content.count("监测量") == 2
    assert "开始日期" in message.content
