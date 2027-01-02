# SPDX-License-Identifier: Apache-2.0
"""Textual ``Content`` renderers for the Autopilot operator view.

Plan section: 4 (polished terminal-first operator view, dezent ASCII art,
consistent rhythm) and section 12 (clean-room visual design).
Boundary: imports stdlib, sibling ``tui`` modules, and ``textual.content``
only; the headless plain-text renderers in ``tui.views`` stay dependency-free.
"""

from __future__ import annotations

import json
from typing import Any, Iterable

from textual.content import Content

from autopilot.core.ledger import scrub
from .keymap import KEYMAP, VIEW_LABELS, VIEW_ORDER, View
from .theme import (
    ACCENT,
    ACCENT_DEEP,
    BORDER,
    ERROR,
    INFO,
    SUCCESS,
    TEXT,
    TEXT_DIM,
    TEXT_SOFT,
    WARNING,
    event_color,
    state_color,
    status_color,
    style_for_mode,
)
from .views import (
    ASCII_BANNER_MARKUP,
    BANNER_MARKUP,
    COMPACT_HEIGHT,
    EMPTY_DETAIL_TEXT,
    Projection,
    _clamp_selection,
    _cost_columns,
    _cost_detail,
    _cost_rows,
    _display_text,
    _event_summary,
    _last_error_lines,
    _ledger_columns,
    _providers_columns,
    _queue_columns,
    _ledger_window,
    _projection_now,
    _cost_number,
    _cost_share,
    _format_usd,
    _short_ts,
    _status_body,
    _task_cost_text,
    _task_metrics,
    _task_runtime_text,
    _task_verify_text,
    active_task_id,
    activity_text,
    control_availability,
    empty_state,
    failure_summary,
    task_progress,
)


def _apply_display_mode(
    content: Content, projection: Projection | None
) -> Content:
    """Strip colours for NO_COLOR and remap the palette in high-contrast mode."""
    if projection is None:
        return content
    if not (projection.monochrome or projection.high_contrast):
        return content
    spans = content.spans
    if not spans:
        return content
    rebuilt = Content(content.plain)
    for span in spans:
        style = style_for_mode(
            span.style,
            high_contrast=projection.high_contrast,
            monochrome=projection.monochrome,
        )
        if style:
            rebuilt = rebuilt.stylize(style, span.start, span.end)
    return rebuilt


_ASCII_GLYPHS = {
    "◆": "*",
    "─": "-",
    "│": "|",
    "·": "|",
    "…": "...",
    "—": "-",
    "–": "-",
    "▸": ">",
    "✦": "*",
    "╭": "/",
    "╮": "\\",
    "╰": "\\",
    "╯": "/",
    "›": ">",
    "↑": "^",
    "↓": "v",
    "✓": "x",
    "▄": "#",
    "▀": "#",
    "█": "#",
    "░": "#",
    "▁": "_",
    "▂": "_",
    "▃": "_",
    "▅": "_",
    "▆": "_",
    "▇": "_",
}


def _translate_ascii(content: Content) -> Content:
    plain = content.plain
    if all(ord(char) < 128 for char in plain):
        return content
    out: list[str] = []
    # Map every original offset, including span end positions, to the offset
    # in the translated text. Glyph replacements can expand (e.g. "..." for
    # "…"), so original positions must not be reused directly.
    translated_offsets = [0]
    length = 0
    for char in plain:
        replacement = _ASCII_GLYPHS.get(char, char)
        out.append(replacement)
        length += len(replacement)
        translated_offsets.append(length)
    translated = "".join(out)
    if translated == plain:
        return content
    rebuilt = Content(translated)
    for span in content.spans:
        start = translated_offsets[span.start]
        end = translated_offsets[span.end]
        if span.style and end > start:
            rebuilt = rebuilt.stylize(span.style, start, end)
    return rebuilt


def _finalize_content(
    content: Content, projection: Projection | None
) -> Content:
    content = _apply_display_mode(content, projection)
    if projection is not None and projection.ascii_mode:
        content = _translate_ascii(content)
    return content


def _text(value: Any, style: str = "") -> Content:
    content = Content(str(value))
    return content.stylize(style) if style else content


def _selection_marker(selected: bool) -> Content:
    return _text(">" if selected else " ", f"bold {ACCENT}")


def _highlight(cells: list[Content], selected: bool) -> list[Content]:
    """Apply the same row selection treatment in every view."""
    if not selected:
        return cells
    return [cell.stylize_before(f"on {BORDER}") for cell in cells]


def _empty_renderable(view: View) -> Content:
    message, hint = empty_state(view)
    return Content("\n").join(
        [
            _text(message, TEXT_SOFT),
            _text(hint, TEXT_DIM),
        ]
    )


def _title(view: View) -> Content:
    index = list(VIEW_ORDER).index(view) + 1
    return Content.assemble(
        ("◆ ", f"bold {ACCENT}"),
        (f"[{index}] {VIEW_LABELS[view]}", f"bold {INFO}"),
    )


def _pad_cell(cell: Content, width: int, align: str) -> Content:
    missing = max(0, width - cell.cell_length)
    if not missing:
        return cell
    if align == "right":
        return Content.assemble(Content(" " * missing), cell)
    if align == "center":
        left = missing // 2
        right = missing - left
        return Content.assemble(
            Content(" " * left), cell, Content(" " * right)
        )
    return Content.assemble(cell, Content(" " * missing))


def _clean_cell_content(
    value: Any, *, ascii_mode: bool
) -> Content:
    """Sanitize a table cell before measuring or wrapping.

    Textual's ``Content`` keeps embedded newlines, tabs and terminal escape
    sequences in its plain text, so a raw cell can split a table row (and an
    OSC sequence can talk to the terminal).  Normalize the plain text here;
    each table cell normally carries one style, so the first span style is
    retained.
    """
    if isinstance(value, Content):
        plain = _display_text(
            value.plain, ascii_mode=ascii_mode, flatten=True
        )
        style = ""
        for span in value.spans:
            style = span.style
            break
        content = Content(plain)
        return content.stylize(style) if style else content
    return _text(
        _display_text(str(value), ascii_mode=ascii_mode, flatten=True)
    )


def _table(
    headers: list[str],
    rows: list[list[Content]],
    *,
    aligns: list[str] | None = None,
    gap: str = "  ",
    max_width: int | None = None,
    ascii_mode: bool = False,
) -> Content:
    aligns = aligns or ["left"] * len(headers)
    cols = len(headers)
    headers = [
        _clean_cell_content(_text(header, f"bold {INFO}"), ascii_mode=ascii_mode)
        for header in headers
    ]
    rows = [
        [
            _clean_cell_content(cell, ascii_mode=ascii_mode)
            for cell in row[:cols]
        ]
        for row in rows
    ]
    widths = [header.cell_length for header in headers]
    for row in rows:
        for index, cell in enumerate(row[:cols]):
            widths[index] = max(widths[index], cell.cell_length)
    if max_width is not None and max_width > 0:
        gaps = max(0, cols - 1) * len(gap)
        available = max(1, max_width - gaps)
        while sum(widths) > available:
            candidates = [i for i in range(cols) if widths[i] > 1]
            if not candidates:
                break
            widest = max(candidates, key=lambda i: widths[i])
            widths[widest] -= 1

    def fit(cell: Content, width: int, align: str) -> Content:
        if cell.cell_length > width:
            cell = cell.truncate(width, ellipsis=True)
        return _pad_cell(cell, width, align)

    def line(cells: list[Content]) -> Content:
        padded = [
            fit(cell, widths[index], aligns[index])
            for index, cell in enumerate(cells)
        ]
        return Content(gap).join(padded).rstrip()

    rule = "-" if ascii_mode else "─"
    lines: list[Content] = [
        line(list(headers)),
        line(
            [
                _text(rule * widths[index], BORDER)
                for index in range(cols)
            ]
        ),
    ]
    lines.extend(line(row) for row in rows)
    return Content("\n").join(lines)


def _kv_grid(
    rows: Iterable[tuple[str, Any]],
    *,
    value_style=None,
    max_width: int | None = None,
) -> Content:
    entries = list(rows)
    width = max(
        (Content(str(label)).cell_length for label, _ in entries), default=0
    )
    if max_width is not None and max_width > 0 and width + 6 > max_width:
        width = max(1, max_width - 6)
    lines: list[Content] = []
    for label, value in entries:
        style = value_style(label, str(value)) if value_style else TEXT
        label_cell = _pad_cell(_text(label, TEXT_DIM), width, "left")
        value_cell = _text(value, style)
        available = (
            max(4, max_width - width - 2)
            if max_width is not None and max_width > 0
            else None
        )
        if available is not None and value_cell.cell_length > available:
            chunks = value_cell.wrap(available)
        else:
            chunks = [value_cell]
        for index, chunk in enumerate(chunks):
            if index == 0:
                lines.append(
                    Content.assemble(label_cell, Content(": "), chunk)
                )
            else:
                lines.append(
                    Content.assemble(Content(" " * (width + 2)), chunk)
                )
    return Content("\n").join(lines)


def _header_token_pieces(projection: Projection) -> list[list[tuple[str, str]]]:
    tokens: list[list[tuple[str, str]]] = [
        [("repo=", TEXT_DIM), (str(projection.repo), TEXT)],
        [("branch=", TEXT_DIM), (str(projection.branch), TEXT)],
        [("mode=", TEXT_DIM), (str(projection.mode), TEXT_SOFT)],
        [
            ("status=", TEXT_DIM),
            (
                str(projection.status),
                f"bold {status_color(projection.status)}",
            ),
        ],
    ]
    done, total = task_progress(projection)
    if total:
        tokens.append(
            [(f"progress={done}/{total} tasks done", TEXT_SOFT)]
        )
    task_id = active_task_id(projection)
    if task_id:
        activity = activity_text(projection)
        tokens.append(
            [
                (
                    f"current={task_id} {activity}".rstrip(),
                    f"bold {ACCENT}",
                )
            ]
        )
    if projection.state_error:
        tokens.append([("state=unreadable", f"bold {ERROR}")])
    if projection.stop_requested:
        tokens.append([("STOP=active", f"bold {ERROR}")])
    if projection.status == "cost_stopped" or str(
        projection.stop_reason or ""
    ).startswith(("cost_brake", "cost_cap")):
        tokens.append([("BRAKE=active", f"bold {WARNING}")])
    return tokens


def header_renderable(
    projection: Projection,
    *,
    width: int | None = None,
    height: int | None = None,
) -> Content:
    lines: list[Content] = []
    if projection.banner_enabled:
        markup = ASCII_BANNER_MARKUP if projection.ascii_mode else BANNER_MARKUP
        banner_content = Content.from_markup(markup)
        banner_width = max(
            (Content(line).cell_length for line in banner_content.plain.splitlines()),
            default=0,
        )
        if (
            (width is not None and banner_width > width)
            or (height is not None and height < COMPACT_HEIGHT)
        ):
            lines.append(
                Content.assemble(("AUTOPILOT", f"bold {ACCENT}"))
            )
        else:
            lines.append(banner_content)
    else:
        lines.append(Content.assemble(("AUTOPILOT", f"bold {ACCENT}")))
    tokens = _header_token_pieces(projection)
    separator = ("   ", "")
    if width is None or width <= 0:
        assembled: list[tuple[str, str]] = []
        for index, token in enumerate(tokens):
            if index:
                assembled.append(separator)
            assembled.extend(token)
        lines.append(Content.assemble(*assembled))
    else:
        current: list[tuple[str, str]] = []
        current_width = 0
        sep_width = len(separator[0])
        for token in tokens:
            token_width = sum(Content(text).cell_length for text, _ in token)
            if current and current_width + sep_width + token_width > width:
                lines.append(Content.assemble(*current))
                current = []
                current_width = 0
            if token_width > width:
                # Hard-split an over-long token so it never overflows.
                if current:
                    lines.append(Content.assemble(*current))
                    current = []
                    current_width = 0
                remaining = token
                while remaining:
                    chunk: list[tuple[str, str]] = []
                    used = 0
                    rest: list[tuple[str, str]] = []
                    for text, style in remaining:
                        if used >= width:
                            rest.append((text, style))
                            continue
                        room = width - used
                        length = Content(text).cell_length
                        if length <= room:
                            chunk.append((text, style))
                            used += length
                        else:
                            chunk.append((text[:room], style))
                            rest.append((text[room:], style))
                            used = width
                    if chunk:
                        lines.append(Content.assemble(*chunk))
                    remaining = rest
            else:
                if current:
                    current.append(separator)
                    current_width += sep_width
                current.extend(token)
                current_width += token_width
        if current:
            lines.append(Content.assemble(*current))
    content = Content("\n").join(lines)
    if projection.ascii_mode:
        # Translate glyphs before wrapping so expansions are accounted for by
        # the width measurement instead of overflowing after wrapping.
        content = _translate_ascii(content)
    if width is not None and width > 0:
        content = Content("\n").join(content.wrap(width))
    return _finalize_content(content, projection)


def footer_renderable(
    current: View | None = None,
    projection: Projection | None = None,
    *,
    width: int | None = None,
) -> Content:
    available = (
        control_availability(current, projection)
        if current is not None and projection is not None
        else None
    )
    content = Content.from_markup(
        KEYMAP.footer_hints_markup(current, available=available, width=width)
    )
    if projection is not None and projection.ascii_mode:
        content = _translate_ascii(content)
    if width is not None and width > 0:
        content = Content("\n").join(content.wrap(width))
    return _finalize_content(content, projection)


def status_renderable(
    message: str,
    projection: Projection | None = None,
    *,
    width: int | None = None,
) -> Content:
    text = str(message or "ready")
    lower = text.lower()
    if (
        "stop" in lower
        or "failed" in lower
        or "unavailable" in lower
        or "error" in lower
    ):
        style = f"bold {ERROR}"
    elif (
        "cost" in lower
        or "brake" in lower
        or "stall" in lower
        or "skipped" in lower
        or "missing" in lower
    ):
        style = f"bold {WARNING}"
    elif text == "ready" or text in {"help", "detail"} or text.startswith("view:"):
        style = INFO
    elif (
        text.startswith("verify: ok")
        or text.startswith("commit:")
        or text.startswith("push: ok")
    ):
        style = f"bold {SUCCESS}"
    else:
        style = f"bold {TEXT_SOFT}"
    if projection is not None and projection.ascii_mode:
        text = _translate_ascii(Content(text)).plain
    content = Content(f"-- {text} --").stylize(style)
    if width is not None and width > 0 and content.cell_length > width:
        content = content.truncate(width, ellipsis=True)
    return _finalize_content(content, projection)


def _queue_renderable(
    projection: Projection, selection: int, width: int | None = None
) -> Content:
    parts: list[Content] = [_title(View.QUEUE)]
    meta_parts: list[tuple[str, str]] = []
    task_id = active_task_id(projection)
    if task_id:
        activity = activity_text(projection)
        meta_parts.extend(
            [
                ("current=", TEXT_DIM),
                (f"{task_id} {activity}".rstrip(), ACCENT),
            ]
        )
    if projection.stop_after:
        if meta_parts:
            meta_parts.append(("   ·   ", TEXT_DIM))
        meta_parts.extend(
            [
                ("stop_after=", TEXT_DIM),
                (str(projection.stop_after), ACCENT),
            ]
        )
    if projection.tasks:
        if meta_parts:
            meta_parts.append(("   ·   ", TEXT_DIM))
        done, total = task_progress(projection)
        meta_parts.extend(
            [
                ("tasks=", TEXT_DIM),
                (str(len(projection.tasks)), ACCENT),
                ("   ·   ", TEXT_DIM),
                ("progress=", TEXT_DIM),
                (f"{done}/{total} done", ACCENT),
            ]
        )
    if meta_parts:
        parts.append(Content(""))
        meta = Content.assemble(*meta_parts)
        if width is not None and width > 0 and meta.cell_length > width:
            parts.extend(meta.wrap(width))
        else:
            parts.append(meta)
    if not projection.tasks:
        parts.append(Content(""))
        if projection.state_error:
            parts.append(_text(f"! {projection.state_error}", f"bold {ERROR}"))
            parts.append(Content(""))
        parts.append(_empty_renderable(View.QUEUE))
        return Content("\n").join(parts)
    selection = _clamp_selection(len(projection.tasks), selection)
    metrics = _task_metrics(projection.events, now=_projection_now(projection))
    rows: list[list[Content]] = []
    for index, task in enumerate(projection.tasks):
        selected = index == selection
        task_id = str(task.get("id", "?"))
        model = str(task.get("model_used") or task.get("model") or "-")
        state = str(task.get("state", "?"))
        task_metric = metrics.get(task_id)
        cells = [
            _selection_marker(selected),
            _text(task_id, TEXT),
            _text(state, state_color(state)),
            _text(task.get("attempts", 0), TEXT_SOFT),
            _text(model, TEXT_SOFT),
            _text(_task_verify_text(task, task_metric), TEXT_SOFT),
            _text(_task_cost_text(task_metric), TEXT_SOFT),
            _text(_task_runtime_text(task_metric), TEXT_SOFT),
            _text(task.get("title", ""), TEXT),
        ]
        rows.append(_highlight(cells, selected))
    headers, aligns, indices = _queue_columns(width)
    if indices != list(range(9)):
        rows = [[row[i] for i in indices] for row in rows]
    parts.append(Content(""))
    parts.append(
        _table(
            headers,
            rows,
            aligns=aligns,
            max_width=width,
            ascii_mode=projection.ascii_mode,
        )
    )
    task = projection.tasks[selection]
    error = task.get("last_error")
    if error:
        parts.append(Content(""))
        for line in _last_error_lines(
            error,
            task,
            width=width,
            ascii_mode=projection.ascii_mode,
        ):
            parts.append(_text(line, ERROR))
    return Content("\n").join(parts)


def _ledger_renderable(
    projection: Projection,
    selection: int,
    ledger_scroll: int = 0,
    width: int | None = None,
) -> Content:
    parts: list[Content] = [_title(View.LEDGER)]
    if not projection.events:
        parts.append(Content(""))
        parts.append(_empty_renderable(View.LEDGER))
        return Content("\n").join(parts)
    start, visible = _ledger_window(projection.events, ledger_scroll)
    selection = _clamp_selection(len(visible), selection)
    end = start + len(visible)
    older = start
    newer = len(projection.events) - end
    indicator = [
        f"showing events {start + 1}-{end} of {len(projection.events)} (redacted)"
    ]
    if older:
        indicator.append(f"{older} older hidden")
    if newer:
        indicator.append(f"{newer} newer hidden")
    indicator.append(f"row {selection + 1}/{len(visible)}")
    parts.append(Content(""))
    parts.append(_text("  ·  ".join(indicator), TEXT_DIM))
    rows: list[list[Content]] = []
    for offset, event in enumerate(visible):
        index = start + offset
        selected = offset == selection
        kind = str(event.get("kind", "?"))
        cells = [
            _selection_marker(selected),
            _text(index + 1, TEXT_DIM),
            _text(_short_ts(event.get("ts")), TEXT_SOFT),
            _text(kind, event_color(kind, event)),
            _text(event.get("task_id", "-"), TEXT),
            _text(_event_summary(event), TEXT_DIM),
        ]
        rows.append(_highlight(cells, selected))
    headers, aligns, indices = _ledger_columns(width)
    if indices != list(range(6)):
        rows = [[row[i] for i in indices] for row in rows]
    parts.append(Content(""))
    parts.append(
        _table(
            headers,
            rows,
            aligns=aligns,
            max_width=width,
            ascii_mode=projection.ascii_mode,
        )
    )
    return Content("\n").join(parts)


def _cost_renderable(
    projection: Projection, selection: int, width: int | None = None
) -> Content:
    from autopilot.core.ledger import cost_summary

    cost = projection.cost or cost_summary([])
    rows = _cost_rows(projection.events)
    selection = _clamp_selection(len(rows), selection)
    reported = _cost_number(cost.get("reported_usd", 0.0))
    estimated = _cost_number(cost.get("estimated_usd", 0.0))
    total = reported + estimated
    parts: list[Content] = [
        _title(View.COST),
        Content(""),
        _kv_grid(
            [
                ("reported_usd", _format_usd(reported)),
                ("estimated_usd", _format_usd(estimated)),
                ("total_usd", _format_usd(total)),
                ("unknown", cost.get("unknown_count", 0)),
                ("blocked", cost.get("blocked_count", 0)),
            ],
            value_style=lambda label, value: (
                ACCENT if label == "total_usd" else TEXT
            ),
            max_width=width,
        ),
        Content(""),
        _text("per-task cost", f"bold {INFO}"),
    ]
    if rows:
        grand_total = sum(row["reported"] + row["estimated"] for row in rows)
        headers, aligns, indices = _cost_columns(width)
        table_rows: list[list[Content]] = []
        for index, row in enumerate(rows):
            selected = index == selection
            row_total = row["reported"] + row["estimated"]
            share = _cost_share(row_total, grand_total)
            cells = [
                _selection_marker(selected),
                _text(row["task"], TEXT),
                _text(_format_usd(row["reported"]), TEXT_SOFT),
                _text(_format_usd(row["estimated"]), TEXT_SOFT),
                _text(row["unknown"], TEXT_DIM),
                _text(share, TEXT_DIM),
            ]
            if indices is None:
                cells = [
                    cells[0],
                    cells[1],
                    _text(_format_usd(row_total), TEXT_SOFT),
                ]
            else:
                cells = [cells[i] for i in indices]
            table_rows.append(_highlight(cells, selected))
        parts.append(Content(""))
        parts.append(
            _table(
                headers,
                table_rows,
                aligns=aligns,
                max_width=width,
                ascii_mode=projection.ascii_mode,
            )
        )
    else:
        parts.append(_empty_renderable(View.COST))
    return Content("\n").join(parts)


def _providers_renderable(
    projection: Projection, selection: int, width: int | None = None
) -> Content:
    parts: list[Content] = [
        _title(View.PROVIDERS),
        Content(""),
        Content.assemble(
            ("providers=", TEXT_DIM),
            (str(len(projection.providers)), ACCENT),
            ("   ·   ", TEXT_DIM),
            ("profiles=", TEXT_DIM),
            (str(len(projection.profiles)), ACCENT),
        ),
    ]
    rows: list[list[str]] = []
    for provider in projection.providers:
        name = str(provider.get("name", "?"))
        status = str(provider.get("status", "configured"))
        detail: list[str] = []
        if provider.get("base_url"):
            detail.append(f"base_url={provider['base_url']}")
        if provider.get("api_key_env"):
            detail.append(f"key_env={provider['api_key_env']}")
        if provider.get("default_model_profile"):
            detail.append(f"profile={provider['default_model_profile']}")
        rows.append(["provider", name, status, "  ".join(detail)])
    for profile in projection.profiles:
        name = str(profile.get("name", "?"))
        model = str(profile.get("model", ""))
        source = str(profile.get("source", ""))
        fallback = profile.get("fallback") or []
        detail = []
        if source:
            detail.append(f"source={source}")
        if fallback:
            detail.append(f"fallback={','.join(str(x) for x in fallback)}")
        rows.append(["profile", name, model, "  ".join(detail)])
    if not rows:
        parts.append(Content(""))
        parts.append(_empty_renderable(View.PROVIDERS))
        return Content("\n").join(parts)
    selection = _clamp_selection(len(rows), selection)
    table_rows: list[list[Content]] = []
    for index, (kind, name, status, detail) in enumerate(rows):
        selected = index == selection
        status_style = (
            state_color(status) if kind == "provider" else TEXT_SOFT
        )
        cells = [
            _selection_marker(selected),
            _text(kind, ACCENT if kind == "provider" else INFO),
            _text(name, TEXT),
            _text(status, status_style),
            _text(detail, TEXT_DIM),
        ]
        table_rows.append(_highlight(cells, selected))
    headers, aligns, indices = _providers_columns(width)
    if indices != list(range(5)):
        table_rows = [[row[i] for i in indices] for row in table_rows]
    parts.append(Content(""))
    parts.append(
        _table(
            headers,
            table_rows,
            aligns=aligns,
            max_width=width,
            ascii_mode=projection.ascii_mode,
        )
    )
    return Content("\n").join(parts)


def _status_value_style(label: str, value: str) -> str:
    if label in {"status", "supervisor_status", "health_status"}:
        return f"bold {status_color(value)}"
    if label.startswith("failure_"):
        return f"bold {WARNING}" if value.startswith("blocked") else f"bold {ERROR}"
    if label == "status_note":
        return TEXT_SOFT
    if label == "state_error":
        return f"bold {ERROR}" if value not in {"", "-"} else TEXT
    if label == "stop_requested":
        return f"bold {ERROR}" if value == "True" else TEXT
    if label == "stop_reason" and value not in {"False", "-"}:
        low = value.lower()
        if low.startswith(("stop_after", "cost_", "stall")):
            return f"bold {WARNING}"
        return f"bold {ERROR}"
    if label in {"health_live", "health_ready"} and value == "False":
        return f"bold {ERROR}"
    if label == "stall_detected" and value == "True":
        return f"bold {WARNING}"
    if label == "alerts_failures" and value not in {"0", "-"}:
        return f"bold {ERROR}"
    if label == "running" and value == "True":
        return INFO
    return TEXT


def _status_renderable(
    projection: Projection, width: int | None = None
) -> Content:
    parts: list[Content] = [_title(View.STATUS)]
    sections: list[tuple[str, list[tuple[str, str]]]] = []
    for line in _status_body(projection)[1:]:
        if not line.strip():
            continue
        if line.strip().startswith("── "):
            sections.append((line.strip()[3:].strip(), []))
            continue
        if ":" in line and sections:
            label, value = line.strip().split(":", 1)
            sections[-1][1].append((label.strip(), value.strip()))
    for section, rows in sections:
        parts.append(Content(""))
        parts.append(_text(f"── {section}", f"bold {INFO}"))
        parts.append(
            _kv_grid(
                rows,
                value_style=_status_value_style,
                max_width=width,
            )
        )
    return Content("\n").join(parts)


def _help_renderable(current: View | None) -> Content:
    parts: list[Content] = [_text("Key bindings", f"bold {INFO}")]
    if current is not None:
        parts.append(
            _text(
                f"Current view: {VIEW_LABELS[current]} (keys for this view are marked *)",
                TEXT_SOFT,
            )
        )
    for title, rows in KEYMAP.help_sections(current):
        parts.append(Content(""))
        parts.append(_text(title, f"bold {INFO}"))
        for key, description in rows:
            parts.append(
                Content.assemble(
                    _pad_cell(_text(key, f"bold {ACCENT}"), 11, "left"),
                    Content("  "),
                    _text(description, TEXT_SOFT),
                )
            )
    return Content("\n").join(parts)


def _detail_value(
    view: View,
    projection: Projection,
    selection: int,
    ledger_scroll: int = 0,
) -> Any:
    if view is View.QUEUE:
        if projection.tasks:
            selection = _clamp_selection(len(projection.tasks), selection)
            return projection.tasks[selection]
        return None
    if view is View.LEDGER:
        if projection.events:
            _start, visible = _ledger_window(
                projection.events, ledger_scroll
            )
            selection = _clamp_selection(len(visible), selection)
            return visible[selection]
        return None
    if view is View.COST:
        rows = _cost_rows(projection.events)
        if rows:
            return _cost_detail(projection, selection)
        return None
    if view is View.PROVIDERS:
        rows: list[dict[str, Any]] = list(projection.providers) + list(
            projection.profiles
        )
        if rows:
            selection = _clamp_selection(len(rows), selection)
            return rows[selection]
        return None
    return {
        "status": projection.status,
        "supervisor_status": projection.supervisor_status,
        "stop_reason": projection.stop_reason,
        "stall": projection.stall,
        "health": projection.health,
        "alerts": projection.alerts,
        "supervision": projection.supervision,
        "current_task": projection.current_task,
        "endless": projection.endless,
    }


def _json_content(value: Any) -> Content:
    payload = json.dumps(scrub(value), indent=2, sort_keys=True)
    lines: list[Content] = []
    for line in payload.splitlines():
        stripped = line.lstrip()
        if stripped.startswith('"') and ":" in line:
            key, _, rest = line.partition(":")
            lines.append(
                Content.assemble(
                    (key + ":", f"bold {INFO}"),
                    (rest, TEXT_SOFT),
                )
            )
        else:
            lines.append(_text(line, TEXT_SOFT))
    return Content("\n").join(lines)


def _detail_renderable(
    view: View,
    projection: Projection,
    selection: int,
    ledger_scroll: int = 0,
) -> Content:
    title = Content.assemble(
        ("◆ ", f"bold {ACCENT}"),
        (f"[detail] {VIEW_LABELS[view]}", f"bold {INFO}"),
    )
    parts: list[Content] = [title, Content("")]
    value = _detail_value(
        view, projection, selection, ledger_scroll=ledger_scroll
    )
    if value is None:
        parts.append(_text(EMPTY_DETAIL_TEXT, TEXT_DIM))
    else:
        parts.append(_json_content(value))
    parts.append(Content(""))
    parts.append(_text("Esc:back", TEXT_DIM))
    return Content("\n").join(parts)


def body_renderable(
    view: View,
    projection: Projection,
    *,
    selection: int = 0,
    help_open: bool = False,
    detail_open: bool = False,
    ledger_scroll: int = 0,
    width: int | None = None,
) -> Content:
    if help_open:
        content = _help_renderable(view)
    elif detail_open:
        content = _detail_renderable(
            view, projection, selection, ledger_scroll=ledger_scroll
        )
    elif view is View.QUEUE:
        content = _queue_renderable(projection, selection, width=width)
    elif view is View.LEDGER:
        content = _ledger_renderable(
            projection,
            selection,
            ledger_scroll=ledger_scroll,
            width=width,
        )
    elif view is View.COST:
        content = _cost_renderable(projection, selection, width=width)
    elif view is View.PROVIDERS:
        content = _providers_renderable(projection, selection, width=width)
    else:
        content = _status_renderable(projection, width=width)
    if projection.ascii_mode:
        content = _translate_ascii(content)
    if width is not None and width > 0:
        content = Content("\n").join(content.wrap(width))
    return _finalize_content(content, projection)


__all__ = [
    "body_renderable",
    "footer_renderable",
    "header_renderable",
    "status_renderable",
]
