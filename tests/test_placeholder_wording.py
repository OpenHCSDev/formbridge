"""An unset field's placeholder is worded by the form config's one owner."""

from dataclasses import dataclass

from objectstate import ObjectState, set_base_config_type

from formbridge.forms.parameter_form_base import ParameterFormConfig
from formbridge.forms.placeholder_wording import PlaceholderWording, PrefixWording


@dataclass
class Config:
    retries: int = 3


def state(**kwargs):
    set_base_config_type(Config)
    return ObjectState(Config(), **kwargs)


def test_the_default_wording_keeps_its_prefix():
    config = ParameterFormConfig(field_id="")
    assert config.placeholder_wording.text(state(), "retries", 3) == "Pipeline default: 3"
    assert PrefixWording("Global").text(state(), "retries", 3) == "Global: 3"


def test_a_wording_member_reads_where_the_value_comes_from():
    class SourceWording(PlaceholderWording):
        def text(self, state, path, value):
            return f"from {state.scope_id or 'nowhere'}: {value}"

    config = ParameterFormConfig(field_id="", placeholder_wording=SourceWording())
    assert config.placeholder_wording.text(state(scope_id="plate"), "retries", 3) == "from plate: 3"


def test_a_wording_names_no_source_unless_its_member_does():
    class ScopeSource(PlaceholderWording):
        def text(self, state, path, value):
            return str(value)

        def source(self, state, path):
            return f"from {state.scope_id}"

    assert PrefixWording("Global").source(state(), "retries") is None
    assert ScopeSource().source(state(scope_id="plate"), "retries") == "from plate"


def test_update_reset_button_styling_uses_compact_symbol_and_stays_visible():
    from types import SimpleNamespace
    from formbridge.utils.styling_utils import RESET_BUTTON_SYMBOL, update_reset_button_styling

    class FakeFont:
        def __init__(self):
            self.underlined = False

        def setUnderline(self, value: bool) -> None:
            self.underlined = value

    class FakeButton:
        def __init__(self):
            self.text = ""
            self.visible = True
            self._font = FakeFont()

        def setText(self, text: str) -> None:
            self.text = text

        def setVisible(self, visible: bool) -> None:
            self.visible = visible

        def font(self) -> FakeFont:
            return self._font

        def setFont(self, font: FakeFont) -> None:
            self._font = font

    s = state()
    btn = FakeButton()
    update_reset_button_styling(btn, s, "", "retries")
    assert btn.text == RESET_BUTTON_SYMBOL
    assert btn.visible is True
    assert btn._font.underlined is False

    s.update_parameter("retries", 7)
    update_reset_button_styling(btn, s, "", "retries")
    assert btn.text == f"*{RESET_BUTTON_SYMBOL}"
    assert btn.visible is True
    assert btn._font.underlined is True

    s.mark_saved()
    update_reset_button_styling(btn, s, "", "retries")
    assert btn.text == RESET_BUTTON_SYMBOL
    assert btn.visible is True
    assert btn._font.underlined is True

    s.reset_parameter("retries")
    update_reset_button_styling(btn, s, "", "retries")
    assert btn.visible is True
    assert btn._font.underlined is False
    s.mark_saved()
    update_reset_button_styling(btn, s, "", "retries")
    assert btn.visible is True
    assert btn._font.underlined is False

    # Inherited field dirty from an unsaved ancestor change keeps reset visible without underline.
    ancestor_dirty = SimpleNamespace(dirty_fields={"retries"}, signature_diff_fields=set())
    update_reset_button_styling(btn, ancestor_dirty, "", "retries")
    assert btn.visible is True
    assert btn._font.underlined is False
