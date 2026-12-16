"""Preview field formatting for manager list items."""


from formbridge.protocols.preview_formatter import PreviewFormatterRegistry
from formbridge.utils.preview_formatters import (
    PreviewFieldFormatRequest,
    check_enabled_field,
    resolve_preview_label,
)


class ManagerPreviewFieldFormatter:
    """Formats field values for AbstractManagerWidget preview segments."""

    def format_field(self, request: PreviewFieldFormatRequest) -> str | None:
        """Format a value using metadata from its actual declaring type."""
        return request.for_request_format_field(self)

    def _format_dataclass_value(self, request: PreviewFieldFormatRequest) -> str | None:

        formatted = PreviewFormatterRegistry.format_field(request.value, request.field_name)
        if formatted is None:
            formatted = self._preview_label_for_config(request.value)
        return formatted

    def _preview_label_for_config(self, config_obj: object) -> str | None:
        if not check_enabled_field(config_obj):
            return None
        resolution = resolve_preview_label(config_obj)
        return resolution.label if resolution is not None else None
