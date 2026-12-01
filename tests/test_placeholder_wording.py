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
