"""Headless ObjectState field filtering and list projection policies."""

from __future__ import annotations

from collections.abc import Mapping

from objectstate import DottedFieldPath
from python_introspect import JsonValue, project_dataclass

from formbridge.bridge.dto import (
    SemanticFields,
    UiObjectStateFieldListQuery,
    UiObjectStateFieldListResult,
    UiObjectStateFieldProjection,
    UiObjectStateFieldScopeProjection,
    UiObjectStateFieldSummary,
    UiObjectStateScopeCatalog,
)
from formbridge.contracts import SCHEMA_VERSION


def project_object_state_fields(
    query: UiObjectStateFieldListQuery,
    catalog: UiObjectStateScopeCatalog,
) -> UiObjectStateFieldListResult:
    """Project scope catalogs through an ObjectState field query."""
    matched_scopes: list[UiObjectStateFieldScopeProjection] = []
    matched_field_count = 0
    returned_field_count = 0
    source_truncated = False
    remaining_offset = query.field_offset
    requested_field_paths = set(query.field_paths)
    requested_scope_ids = set(query.scope_ids)
    contains_terms = query.contains_terms

    for scope in catalog.scopes:
        scope_id = scope.identity.object_state_scope_id
        if requested_scope_ids and scope_id not in requested_scope_ids:
            continue
        if scope.field_page and scope.field_page.truncated:
            source_truncated = True
        field_paths = tuple(field.address.field_path for field in scope.fields)
        container_field_paths = frozenset(
            fp
            for fp in field_paths
            if any(
                DottedFieldPath(fp).contains_path(other_path)
                for other_path in field_paths
                if other_path != fp
            )
        )
        fields: list[UiObjectStateFieldProjection] = []
        for field in scope.fields:
            field_path = field.address.field_path
            exact_field_match = field_path in requested_field_paths
            if requested_field_paths and not exact_field_match:
                continue
            if contains_terms and not any(
                term in field_path.lower() for term in contains_terms
            ):
                continue
            if _is_excluded_container_field(query, field_path, exact_field_match, container_field_paths):
                continue
            if not query.include_clean_fields and not SemanticFields.matches(field):
                continue
            if not query.field_filter.matches(field):
                continue
            matched_field_count += 1
            if remaining_offset:
                remaining_offset -= 1
                continue
            if query.return_limit and returned_field_count >= query.return_limit:
                continue
            fields.append(_project_field(query, field))
            returned_field_count += 1
        if fields:
            matched_scopes.append(
                UiObjectStateFieldScopeProjection(
                    scope_id=scope_id,
                    object_type=scope.object_type,
                    dirty_field_count=scope.dirty_field_count,
                    signature_diff_field_count=scope.signature_diff_field_count,
                    has_unsaved_changes=scope.has_unsaved_changes,
                    has_default_overrides=scope.has_default_overrides,
                    fields=tuple(fields),
                )
            )

    next_offset = None
    if matched_field_count > query.field_offset + returned_field_count:
        next_offset = query.field_offset + returned_field_count

    return UiObjectStateFieldListResult(
        schema_version=SCHEMA_VERSION,
        object_state_token=catalog.object_state_token,
        current_branch=catalog.current_branch,
        current_snapshot_index=catalog.current_snapshot_index,
        requested_scope_ids=query.scope_ids,
        field_paths=query.field_paths,
        field_path_contains=query.field_path_contains,
        field_filter=query.field_filter,
        include_container_fields=query.include_container_fields,
        matched_scope_count=len(matched_scopes),
        matched_field_count=matched_field_count,
        returned_field_count=returned_field_count,
        field_limit=query.field_limit,
        field_offset=query.field_offset,
        next_offset=next_offset,
        truncated=(
            source_truncated or matched_field_count > query.field_offset + returned_field_count
        ),
        scopes=tuple(matched_scopes),
        errors=catalog.errors,
        warnings=catalog.warnings,
    )


def _is_excluded_container_field(
    query: UiObjectStateFieldListQuery,
    field_path: str,
    exact_field_match: bool,
    container_field_paths: set[str] | frozenset[str],
) -> bool:
    if query.include_container_fields or exact_field_match:
        return False
    return field_path in container_field_paths


def _project_field(
    query: UiObjectStateFieldListQuery,
    field: UiObjectStateFieldSummary,
) -> UiObjectStateFieldProjection:
    return project_dataclass(
        UiObjectStateFieldProjection,
        field,
        field_path=field.address.field_path,
        raw_value=_compact_value(query, field.raw_value),
        resolved_value=_compact_value(query, field.resolved_value),
    )


def _compact_value(
    query: UiObjectStateFieldListQuery,
    value: JsonValue | None,
) -> JsonValue | None:
    if isinstance(value, str) and len(value) > query.max_value_chars:
        return {
            "type": "str",
            "length": len(value),
            "truncated": True,
            "preview": value[: query.max_value_chars],
        }
    if isinstance(value, (list, tuple)) and len(value) > query.max_value_items:
        return {
            "type": "sequence",
            "length": len(value),
            "truncated": True,
            "preview": tuple(value[: query.max_value_items]),
        }
    if isinstance(value, Mapping) and len(value) > query.max_value_items:
        preview = tuple(value.items())[: query.max_value_items]
        return {
            "type": "mapping",
            "length": len(value),
            "truncated": True,
            "preview": {str(key): item for key, item in preview},
        }
    return value
