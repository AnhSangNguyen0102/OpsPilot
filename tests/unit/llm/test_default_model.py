from opspilot.config import Settings
from opspilot.llm.schemas import TokenUsage
from opspilot.llm.usage import estimate_cost


def test_default_model_has_a_price() -> None:
    """Without a price the cost of every agent run would be logged as unknown."""
    default_model = Settings.model_fields["LLM_MODEL"].default
    usage = TokenUsage(input_tokens=1_000_000, output_tokens=600_000, thinking_tokens=400_000)

    assert estimate_cost(default_model, usage) == 9.0
