# SPDX-License-Identifier: Apache-2.0
"""Textual application for the terminal-first operator view.

Plan section: 4 (Terminal UI operator view: four-region layout, keypress view
switching, policy-mediated controls, optional ASCII banner) and section 5
(TUI is a read-only projection of state/ledger plus injected controls).
Boundary: imports stdlib, sibling ``tui`` modules, and ``autopilot.core``
state/ledger readers via ``views`` only. Textual is imported lazily so the
package imports cleanly in headless/CI environments without optional UI deps.
"""

from __future__ import annotations

import os
from pathlib import Path

from .keymap import KEYMAP, VIEW_LABELS, VIEW_ORDER, View
from .status import StatusLine
from .views import (
    Projection,
    active_task_id,
    control_availability,
    event_flash,
    item_count,
    ledger_scroll_limit,
    load_projection,
    render_detail,
    render_header,
    render_screen,
    render_view,
    state_signature,
    utc_now_iso,
)


def _default_state_dir() -> Path:
    raw = os.environ.get("AUTOPILOT_HOME", "").strip()
    if raw:
        return Path(raw)
    return Path.home() / ".local" / "state" / "autopilot"


def build_app(
    state_dir: Path | None = None,
    *,
    banner: bool | None = None,
    refresh_s: float = 1.0,
    controller=None,
    config_path: Path | str | None = None,
):
    """Build and return the Textual ``AutopilotApp`` instance (lazy import)."""
    try:
        from textual.app import App, ComposeResult
        from textual.binding import Binding
        from textual.geometry import Size
        from textual.widgets import Static
    except ImportError as exc:  # pragma: no cover - depends on environment
        raise RuntimeError(
            "The TUI requires the 'textual' package; install project dependencies "
            "(pip install textual==8.2.8) or run headless 'autopilot run'."
        ) from exc

    from .render import (
        body_renderable,
        footer_renderable,
        header_renderable,
        status_renderable,
    )
    from .theme import AUTOPILOT_THEME_NAME, build_autopilot_theme

    root = Path(state_dir) if state_dir is not None else _default_state_dir()

    class ScrollableStatic(Static):
        """Static panel whose virtual height tracks its rendered content."""

        @property
        def is_scrollable(self) -> bool:
            return True

        def _content_virtual_size(self, width: int) -> Size:
            try:
                content = self.content
                plain = getattr(content, "plain", None)
                if plain is None:
                    plain = str(content)
                lines = max(1, len(str(plain).splitlines()))
            except Exception:
                lines = 1
            return Size(max(1, width), lines)

        def _sync_virtual_size(self) -> None:
            try:
                width = max(1, int(self.size.width or 0))
                virtual = self._content_virtual_size(width)
                if virtual != self.virtual_size:
                    self.virtual_size = virtual
                    if self.is_scrollable:
                        self._scroll_update(virtual)
            except Exception:
                pass

        def update(self, content="", *, layout: bool = True) -> None:
            super().update(content, layout=layout)
            self._sync_virtual_size()

        def _size_updated(
            self, size, virtual_size, container_size, layout: bool = True
        ) -> bool:
            size_changed = self._size != size
            if size_changed:
                self._set_dirty()
            if (
                size_changed
                or container_size != self.container_size
                or self._content_virtual_size(size.width).height
                != self.virtual_size.height
            ):
                self._layout_cache.clear()
                self._size = size
                self._container_size = size - self.styles.gutter.totals
                own_virtual = self._content_virtual_size(
                    max(1, self.size.width)
                )
                self.virtual_size = own_virtual
                self._scroll_update(own_virtual)
            return size_changed or self._container_size != container_size

    class AutopilotApp(App[None]):
        CSS = """
        Screen {
            layout: vertical;
            background: $autopilot-bg;
            color: $autopilot-text;
        }
        #header {
            height: auto;
            background: $autopilot-bg;
            color: $autopilot-text;
            padding: 1 2 0 2;
        }
        #body {
            height: 1fr;
            background: $autopilot-surface;
            color: $autopilot-text;
            border: round $autopilot-border;
            border-left: solid $autopilot-accent;
            padding: 1 2;
            margin: 1 2 0 2;
            overflow-y: auto;
        }
        #status {
            height: 1;
            background: $autopilot-bg;
            color: $autopilot-info;
            padding: 0 2;
            margin: 1 2 0 2;
        }
        #footer {
            height: auto;
            min-height: 2;
            max-height: 3;
            background: $autopilot-surface;
            color: $autopilot-text-soft;
            border-top: solid $autopilot-border;
            padding: 0 2;
            margin: 1 2 0 2;
        }
        Screen.compact #header {
            padding: 0 1;
        }
        Screen.compact #body {
            margin: 0 1;
            padding: 0 1;
        }
        Screen.compact #status {
            margin: 0 1;
            padding: 0 1;
        }
        Screen.compact #footer {
            min-height: 1;
            max-height: 3;
            padding: 0 1;
            margin: 0 1;
        }
        Screen.short #header {
            padding: 0 1;
        }
        Screen.short #footer {
            min-height: 1;
            max-height: 2;
        }
        """

        BINDINGS = [
            Binding("1", "show_view('queue')", "Batch/Queue"),
            Binding("2", "show_view('ledger')", "Live Ledger"),
            Binding("3", "show_view('cost')", "Run & Cost"),
            Binding("4", "show_view('providers')", "Provider Status"),
            Binding("5", "show_view('status')", "Status"),
            Binding("tab", "cycle_view", "Next view", priority=True),
            Binding(
                "shift+tab", "cycle_view_reverse", "Prev view", priority=True
            ),
            Binding("j", "move_down", "Down"),
            Binding("k", "move_up", "Up"),
            Binding("down", "move_down", "Down"),
            Binding("up", "move_up", "Up"),
            Binding("enter", "drilldown", "Detail"),
            Binding("?", "toggle_help", "Help"),
            Binding("escape", "back", "Back"),
            Binding("s", "stop", "STOP"),
            Binding("b", "cost_brake", "Cost brake"),
            Binding("r", "restart_stalled", "Restart stalled"),
            Binding("q", "quit", "Quit"),
        ]

        def __init__(self) -> None:
            super().__init__()
            self.controller = controller
            self.current_view = View.QUEUE
            self.help_open = False
            self.detail_open = False
            self.selection = 0
            self._selections: dict[View, int] = {view: 0 for view in VIEW_ORDER}
            self._view_history: list[View] = []
            self._ledger_scroll = 0
            self._compact = False
            self._short = False
            self._tiny = False
            self.status = StatusLine("ready")
            self.projection: Projection = load_projection(
                root, banner=banner, config_path=config_path
            )
            self._apply_theme_mode()
            self._signature = state_signature(root)
            self._event_count = len(self.projection.events)

        def compose(self) -> ComposeResult:
            yield Static("", id="header")
            yield ScrollableStatic("", id="body")
            yield Static("", id="status")
            yield Static("", id="footer")

        def _apply_theme_mode(self) -> None:
            self.register_theme(
                build_autopilot_theme(
                    high_contrast=bool(self.projection.high_contrast),
                    monochrome=bool(self.projection.monochrome),
                )
            )
            self.theme = AUTOPILOT_THEME_NAME

        def _terminal_width(self) -> int:
            try:
                return int(getattr(self.size, "width", 0) or 0)
            except Exception:
                return 0

        def _terminal_height(self) -> int:
            try:
                return int(getattr(self.size, "height", 0) or 0)
            except Exception:
                return 0

        def _apply_responsive_classes(self) -> None:
            width = self._terminal_width()
            height = self._terminal_height()
            self._compact = (width > 0 and width < 100) or (
                height > 0 and height < 24
            )
            self._short = height > 0 and height < 24
            self._tiny = width > 0 and width < 60
            try:
                screen = self.screen
            except Exception:
                return
            try:
                screen.set_class(self._compact, "compact")
                screen.set_class(self._short, "short")
                screen.set_class(self._tiny, "tiny")
            except Exception:
                pass

        def on_resize(self, event) -> None:  # Textual Resize event
            self._apply_responsive_classes()
            if getattr(self, "_mounted", False):
                try:
                    self._refresh_widgets()
                except Exception:
                    pass

        def on_mount(self) -> None:
            self._mounted = True
            self._apply_responsive_classes()
            self.refresh_projection(force=True)
            if refresh_s > 0:
                self.set_interval(refresh_s, self.tick)

        def _clamp_selection(self) -> None:
            count = item_count(self.current_view, self.projection)
            if count <= 0:
                self.selection = 0
            else:
                self.selection = max(0, min(self.selection, count - 1))
            self._selections[self.current_view] = self.selection

        def _header_width(self) -> int | None:
            width = self._terminal_width()
            if width <= 0:
                return None
            overhead = 4 if self._compact else 8
            return max(10, width - overhead)

        def _body_width(self) -> int | None:
            width = self._terminal_width()
            if width <= 0:
                return None
            # Large terminals keep the full, deterministic snapshot layout.
            if width >= 110:
                return None
            overhead = 6 if self._compact else 10
            return max(10, width - overhead)

        def _footer_width(self) -> int | None:
            width = self._terminal_width()
            if width <= 0:
                return None
            overhead = 4 if self._compact else 8
            return max(10, width - overhead)

        def _body_text(self) -> str:
            width = self._body_width()
            if self.help_open:
                return "\n".join(KEYMAP.help_lines(self.current_view))
            if self.detail_open:
                return render_detail(
                    self.current_view,
                    self.projection,
                    selection=self.selection,
                    ledger_scroll=self._ledger_scroll,
                    width=width,
                )
            return render_view(
                self.current_view,
                self.projection,
                selection=self.selection,
                ledger_scroll=self._ledger_scroll,
                width=width,
            )

        def _refresh_widgets(self) -> None:
            self.query_one("#header", Static).update(
                header_renderable(
                    self.projection,
                    width=self._header_width(),
                    height=self._terminal_height() or None,
                )
            )
            self.query_one("#body", Static).update(
                body_renderable(
                    self.current_view,
                    self.projection,
                    selection=self.selection,
                    help_open=self.help_open,
                    detail_open=self.detail_open,
                    ledger_scroll=self._ledger_scroll,
                    width=self._body_width(),
                )
            )
            self.query_one("#status", Static).update(
                status_renderable(
                    self.status.current(),
                    self.projection,
                    width=self._header_width(),
                )
            )
            self.query_one("#footer", Static).update(
                footer_renderable(
                    self.current_view,
                    self.projection,
                    width=self._footer_width(),
                )
            )
            self._ensure_selection_visible()

        def _ensure_selection_visible(self) -> None:
            """Keep the selected row inside the scrollable body viewport."""
            if self.help_open:
                return
            target = None
            for index, line in enumerate(self._body_text().splitlines()):
                if line.lstrip().startswith("> "):
                    target = index
                    break
            if target is None:
                return
            try:
                body = self.query_one("#body", Static)
            except Exception:
                return
            height = int(getattr(getattr(body, "size", None), "height", 0) or 0)
            if height <= 0:
                return
            viewport = max(1, height - 4)
            offset = int(getattr(getattr(body, "scroll_offset", None), "y", 0) or 0)
            if target < offset:
                body.scroll_to(y=max(0, target), animate=False)
            elif target >= offset + viewport:
                body.scroll_to(y=max(0, target - viewport + 1), animate=False)

        def _reset_body_scroll(self) -> None:
            try:
                body = self.query_one("#body", Static)
            except Exception:
                return
            body.scroll_to(y=0, animate=False)

        # Plain-text accessors used by headless snapshot/parity tests.
        def plain_header_text(self) -> str:
            return render_header(
                self.projection,
                width=self._header_width(),
                height=self._terminal_height() or None,
            )

        def plain_body_text(self) -> str:
            return self._body_text()

        def plain_footer_text(self) -> str:
            available = control_availability(
                self.current_view, self.projection
            )
            return KEYMAP.footer_hints(
                self.current_view,
                available=available,
                width=self._footer_width(),
            )

        def refresh_projection(self, *, force: bool = False) -> bool:
            signature = state_signature(root)
            if not force and signature == self._signature:
                return False
            old_count = self._event_count
            old_mode = (
                self.projection.high_contrast,
                self.projection.monochrome,
            )
            self.projection = load_projection(
                root, banner=banner, config_path=config_path
            )
            new_mode = (
                self.projection.high_contrast,
                self.projection.monochrome,
            )
            if new_mode != old_mode:
                self._apply_theme_mode()
            self._signature = signature
            new_events = (
                self.projection.events[old_count:]
                if old_count <= len(self.projection.events)
                else []
            )
            self._event_count = len(self.projection.events)
            flash = None
            for event in new_events:
                message = event_flash(event)
                if message:
                    flash = message
            if flash:
                self.status.set(flash, ttl_s=4.0)
            self._ledger_scroll = min(
                self._ledger_scroll, ledger_scroll_limit(self.projection)
            )
            self._clamp_selection()
            self._refresh_widgets()
            return True

        def _is_live(self) -> bool:
            return (
                self.projection.status == "running"
                or self.projection.running
                or active_task_id(self.projection) is not None
            )

        def tick(self) -> None:
            was_active = self.status.active
            current = self.status.current()
            if state_signature(root) != self._signature:
                self.refresh_projection()
                return
            live = self._is_live()
            if live:
                # Keep the elapsed-time readout ticking while a task runs.
                self.projection.now = utc_now_iso()
            if current != self.status.current() or (
                was_active and not self.status.active
            ) or live:
                self._refresh_widgets()

        def _set_status(self, message: str, *, ttl_s: float | None = None) -> None:
            self.status.set(message, ttl_s=ttl_s)
            self._refresh_widgets()

        def action_show_view(self, view_name: str) -> None:
            self._switch_view(View(view_name))

        def action_cycle_view(self) -> None:
            self._switch_view(KEYMAP.cycle(self.current_view))

        def action_cycle_view_reverse(self) -> None:
            self._switch_view(KEYMAP.cycle(self.current_view, reverse=True))

        def _switch_view(self, view: View, *, record_history: bool = True) -> None:
            if record_history and view is not self.current_view:
                self._view_history.append(self.current_view)
            self.current_view = view
            self.help_open = False
            self.detail_open = False
            self._ledger_scroll = 0
            self.selection = self._selections.get(view, 0)
            self._clamp_selection()
            self._set_status(f"view: {VIEW_LABELS[view]}")
            self._reset_body_scroll()

        def action_toggle_help(self) -> None:
            self.help_open = not self.help_open
            if self.help_open:
                self.detail_open = False
            self._set_status("help" if self.help_open else "ready")
            self._reset_body_scroll()

        def action_back(self) -> None:
            if self.help_open:
                self.help_open = False
                self._set_status("ready")
                self._reset_body_scroll()
                return
            if self.detail_open:
                self.detail_open = False
                self._set_status("ready")
                self._reset_body_scroll()
                return
            if self._view_history:
                previous = self._view_history.pop()
                self._switch_view(previous, record_history=False)
                return
            self._set_status("ready")

        def action_move_down(self) -> None:
            if self.help_open:
                return
            count = item_count(self.current_view, self.projection)
            if count <= 0:
                return
            if self.current_view is View.LEDGER:
                if self.selection < count - 1:
                    self.selection += 1
                    self._selections[self.current_view] = self.selection
                    self._refresh_widgets()
                elif self._ledger_scroll > 0:
                    self._ledger_scroll -= 1
                    self._refresh_widgets()
                return
            if self.selection < count - 1:
                self.selection += 1
                self._selections[self.current_view] = self.selection
                self._refresh_widgets()

        def action_move_up(self) -> None:
            if self.help_open:
                return
            count = item_count(self.current_view, self.projection)
            if count <= 0:
                return
            if self.current_view is View.LEDGER:
                if self.selection > 0:
                    self.selection -= 1
                    self._selections[self.current_view] = self.selection
                    self._refresh_widgets()
                elif self._ledger_scroll < ledger_scroll_limit(self.projection):
                    self._ledger_scroll += 1
                    self._refresh_widgets()
                return
            if self.selection > 0:
                self.selection -= 1
                self._selections[self.current_view] = self.selection
                self._refresh_widgets()

        def action_drilldown(self) -> None:
            if self.help_open:
                return
            self.detail_open = True
            self._set_status("detail")

        def _run_control(self, action: str, reason: str) -> None:
            if self.controller is None:
                self._set_status(
                    "controls unavailable (launch via 'autopilot tui')"
                )
                return
            method = getattr(self.controller, action, None)
            if not callable(method):
                self._set_status(f"{action} unavailable")
                return
            try:
                result = method(reason)
                message = getattr(result, "message", None) or str(result)
            except Exception as exc:  # keep the UI responsive on control errors
                message = f"{action} failed: {exc} — inspect Status view"
            # Immediate feedback: status line flashes and the forced refresh
            # repaints the header (STOP=active / BRAKE=active) right away.
            self.status.set(message, ttl_s=4.0)
            self.refresh_projection(force=True)

        def action_stop(self) -> None:
            self._run_control("stop", "operator stop (tui)")

        def action_cost_brake(self) -> None:
            self._run_control("cost_brake", "operator cost brake (tui)")

        def action_restart_stalled(self) -> None:
            self._run_control("restart_stalled", "operator restart (tui)")

        def action_quit(self) -> None:
            self.exit()

        def snapshot_text(self) -> str:
            """Pure text snapshot matching the current app state and size."""
            return render_screen(
                self.current_view,
                self.projection,
                status_message=self.status.current(),
                help_open=self.help_open,
                selection=self.selection,
                detail_open=self.detail_open,
                ledger_scroll=self._ledger_scroll,
                width=self._header_width(),
                body_width=self._body_width(),
                footer_width=self._footer_width(),
                height=self._terminal_height() or None,
            )

    return AutopilotApp()


def run_tui(
    state_dir: Path | None = None,
    *,
    banner: bool | None = None,
    controller=None,
    refresh_s: float = 1.0,
    config_path: Path | str | None = None,
) -> int:
    """Launch the Textual operator view; raises RuntimeError if unavailable."""
    app = build_app(
        state_dir,
        banner=banner,
        controller=controller,
        refresh_s=refresh_s,
        config_path=config_path,
    )
    app.run()
    return 0


def export_snapshots(
    state_dir: Path | None = None,
    *,
    banner: bool | None = None,
    view: str | None = None,
    config_path: Path | str | None = None,
) -> str:
    """Render read-only snapshots of the views from real state/ledger files."""
    root = Path(state_dir) if state_dir is not None else _default_state_dir()
    projection = load_projection(root, banner=banner, config_path=config_path)
    if view:
        views = (View(view),)
    else:
        views = VIEW_ORDER
    blocks = [
        render_screen(
            selected,
            projection,
            status_message="snapshot",
        )
        for selected in views
    ]
    return "\n\n".join(blocks)
