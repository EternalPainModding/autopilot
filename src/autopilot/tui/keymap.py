# SPDX-License-Identifier: Apache-2.0
"""Keymap and footer hint bar generation for the TUI operator view.

Plan section: 4 (numbered jumps 1-5, Tab/Shift-Tab cycling, context footer
hints, ``?`` help, ``Esc`` back, ``q`` quit, policy-mediated controls).
Boundary: stdlib only; no core, provider, harness, or legacy imports.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from enum import Enum

from .theme import ACCENT, BACKGROUND, INFO, TEXT_DIM, TEXT_SOFT


class View(str, Enum):
    QUEUE = "queue"
    LEDGER = "ledger"
    COST = "cost"
    PROVIDERS = "providers"
    STATUS = "status"


VIEW_ORDER: tuple[View, ...] = (
    View.QUEUE,
    View.LEDGER,
    View.COST,
    View.PROVIDERS,
    View.STATUS,
)

VIEW_LABELS: dict[View, str] = {
    View.QUEUE: "Batch/Queue",
    View.LEDGER: "Live Ledger",
    View.COST: "Run & Cost",
    View.PROVIDERS: "Provider Status",
    View.STATUS: "Status",
}


@dataclass(frozen=True)
class Binding:
    key: str
    action: str
    description: str


class Keymap:
    """Single source of truth for view jumps, navigation, controls, and hints."""

    def __init__(self) -> None:
        self.numbered: dict[str, View] = {
            str(index + 1): view for index, view in enumerate(VIEW_ORDER)
        }
        self.global_bindings: tuple[Binding, ...] = (
            Binding("tab", "cycle", "next view"),
            Binding("shift+tab", "cycle_reverse", "prev view"),
            Binding("?", "help", "help"),
            Binding("escape", "back", "back"),
            Binding("q", "quit", "quit"),
        )
        self.navigation_bindings: tuple[Binding, ...] = (
            Binding("j/down", "move_down", "down"),
            Binding("k/up", "move_up", "up"),
            Binding("enter", "drilldown", "detail"),
        )
        self.control_bindings: tuple[Binding, ...] = (
            Binding("s", "stop", "STOP (cooperative: active task runs to completion and can commit)"),
            Binding("b", "cost_brake", "cost brake"),
            Binding("r", "restart_stalled", "restart stalled"),
        )
        self.view_bindings: dict[View, tuple[Binding, ...]] = {
            View.QUEUE: self.navigation_bindings + self.control_bindings,
            View.LEDGER: self.navigation_bindings + self.control_bindings,
            View.COST: self.navigation_bindings + self.control_bindings,
            View.PROVIDERS: self.navigation_bindings + self.control_bindings,
            # Status has no selectable rows, so only controls apply there.
            View.STATUS: self.control_bindings,
        }

    def view_for_key(self, key: str) -> View | None:
        return self.numbered.get(key)

    def cycle(self, current: View, *, reverse: bool = False) -> View:
        index = VIEW_ORDER.index(current)
        step = -1 if reverse else 1
        return VIEW_ORDER[(index + step) % len(VIEW_ORDER)]

    def resolve(self, key: str, current: View) -> tuple[str, View]:
        """Resolve a keypress into an action name and resulting view."""
        target = self.view_for_key(key)
        if target is not None:
            return "show_view", target
        if key in {"tab", "shift+tab"}:
            return "cycle", self.cycle(current, reverse=key == "shift+tab")
        navigation = {
            "j": "move_down",
            "down": "move_down",
            "k": "move_up",
            "up": "move_up",
            "enter": "drilldown",
        }
        controls = {
            "s": "stop",
            "b": "cost_brake",
            "r": "restart_stalled",
        }
        mapping = {
            "?": "help",
            "escape": "back",
            "q": "quit",
            **navigation,
            **controls,
        }
        return mapping.get(key, "noop"), current

    def context_bindings(
        self, current: View, *, available: set[str] | None = None
    ) -> tuple[Binding, ...]:
        bindings = self.view_bindings.get(current, self.navigation_bindings)
        if available is None:
            return bindings
        return tuple(
            binding for binding in bindings if binding.action in available
        )

    @staticmethod
    def _compact(binding: Binding) -> tuple[str, str] | None:
        key = binding.key
        desc = binding.description
        if key == "j/down":
            return "j/k", "move"
        if key == "k/up":
            return None
        if key == "enter":
            return key, "detail"
        if key == "s":
            return key, "STOP"
        if key == "b":
            return key, "brake"
        if key == "r":
            return key, "restart"
        if key == "tab":
            return key, "next"
        if key == "shift+tab":
            return key, "prev"
        if key == "escape":
            return "esc", "back"
        return key, desc

    def _compact_context_items(
        self, current: View, available: set[str] | None
    ) -> list[tuple[str, str, str]]:
        """Return ``(action, key, description)`` compact context hints."""
        items: list[tuple[str, str, str]] = []
        for binding in self.context_bindings(current, available=available):
            item = self._compact(binding)
            if item is not None:
                items.append((binding.action, item[0], item[1]))
        return items

    @staticmethod
    def _context_priority(action: str) -> int:
        return {
            "stop": 0,
            "move_down": 1,
            "move_up": 2,
            "drilldown": 3,
            "cost_brake": 4,
            "restart_stalled": 5,
        }.get(action, 9)

    def _narrow_tab_tokens(
        self, current: View, width: int, *, reserve: int = 0
    ) -> tuple[list[str], list[str]]:
        """Plain/markup tab rows that shrink gracefully with the width."""
        active_key = next(
            key for key, view in self.numbered.items() if view is current
        )
        label = VIEW_LABELS[current]
        plain_full = [
            f"{key}:*{label}" if view is current else key
            for key, view in self.numbered.items()
        ]
        markup_full = []
        for key, view in self.numbered.items():
            if view is current:
                markup_full.append(
                    f"[bold {BACKGROUND} on {ACCENT}] {key} {label} [/]"
                )
            else:
                markup_full.append(f"[{INFO}]{key}[/]")
        budget = width - (2 + reserve if reserve else 0)
        if len("  ".join(plain_full)) <= budget:
            return plain_full, markup_full
        plain_short = [
            f"{key}:*" if view is current else key
            for key, view in self.numbered.items()
        ]
        markup_short = []
        for key, view in self.numbered.items():
            if view is current:
                markup_short.append(
                    f"[bold {BACKGROUND} on {ACCENT}] {key}* [/]"
                )
            else:
                markup_short.append(f"[{INFO}]{key}[/]")
        if len("  ".join(plain_short)) <= budget:
            return plain_short, markup_short
        plain_min = [
            f"{key}*" if view is current else key
            for key, view in self.numbered.items()
        ]
        markup_min = []
        for key, view in self.numbered.items():
            if view is current:
                markup_min.append(
                    f"[bold {BACKGROUND} on {ACCENT}]{key}*[/]"
                )
            else:
                markup_min.append(f"[{INFO}]{key}[/]")
        if len("  ".join(plain_min)) <= budget:
            return plain_min, markup_min
        others = " ".join(
            key
            for key, view in self.numbered.items()
            if view is not current
        )
        plain_tiny = [f"{active_key}*"]
        markup_tiny = [
            f"[bold {BACKGROUND} on {ACCENT}]{active_key}*[/]"
        ]
        if others and len("  ".join(plain_tiny + [others])) <= budget:
            plain_tiny.append(others)
            markup_tiny.append(f"[{INFO}]{others}[/]")
        return plain_tiny, markup_tiny

    def _select_narrow_hints(
        self,
        current: View,
        available: set[str] | None,
        width: int,
        *,
        used_width: int,
    ) -> list[tuple[str, str]]:
        """Choose compact context/global hints that fit the remaining width."""
        candidates: list[tuple[int, int, str, str]] = []
        order = 0
        for action, key, desc in self._compact_context_items(current, available):
            candidates.append(
                (
                    self._context_priority(action),
                    order,
                    key,
                    desc,
                )
            )
            order += 1
        global_priority = {"help": 0, "back": 6, "quit": 2}
        for binding in self.global_bindings:
            if binding.action in {"cycle", "cycle_reverse"}:
                continue
            item = self._compact(binding)
            if item is None:
                continue
            priority = 1 if binding.action == "help" else global_priority.get(
                binding.action, 5
            )
            # Keep the help hint required; other globals are optional.
            candidates.append((priority, order, item[0], item[1]))
            order += 1

        def joined(items: list[tuple[str, str]]) -> str:
            return "  ".join(f"{key}:{desc}" for key, desc in items)

        selected: list[tuple[int, int, str, str]] = []
        # ?:help is always visible, even on very small terminals.
        help_item = next(
            (c for c in candidates if c[2] == "?" and c[3] == "help"), None
        )
        if help_item is not None:
            selected.append(help_item)
            candidates.remove(help_item)
        for candidate in sorted(candidates, key=lambda c: (c[0], c[1])):
            trial = selected + [candidate]
            trial_sorted = sorted(trial, key=lambda c: c[1])
            if used_width + 2 + len(joined([(c[2], c[3]) for c in trial_sorted])) <= width:
                selected = trial
        return [(c[2], c[3]) for c in sorted(selected, key=lambda c: c[1])]

    def footer_hints(
        self,
        current: View | None = None,
        *,
        available: set[str] | None = None,
        width: int | None = None,
    ) -> str:
        full_parts: list[str] = []
        for key, view in self.numbered.items():
            label = VIEW_LABELS[view]
            marker = "*" if view is current else ""
            full_parts.append(f"{key}:{marker}{label}")
        if current is not None:
            for binding in self.context_bindings(current, available=available):
                full_parts.append(f"{binding.key}:{binding.description}")
        for binding in self.global_bindings:
            full_parts.append(f"{binding.key}:{binding.description}")
        full_text = " | ".join(full_parts)
        narrow = width is not None and current is not None and (
            width < 100 or len(full_text) > width
        )
        if not narrow:
            return full_text

        assert width is not None and current is not None
        tabs, _markup = self._narrow_tab_tokens(current, width, reserve=6)
        tab_text = "  ".join(tabs)
        hints = self._select_narrow_hints(
            current,
            available,
            width,
            used_width=len(tab_text),
        )
        hint_text = "  ".join(f"{key}:{desc}" for key, desc in hints)
        if hint_text and len(tab_text) + 2 + len(hint_text) <= width:
            return f"{tab_text}  {hint_text}"
        if len(tab_text) <= width:
            return tab_text
        return tab_text[: max(0, width)]

    def footer_hints_markup(
        self,
        current: View | None = None,
        *,
        available: set[str] | None = None,
        width: int | None = None,
    ) -> str:
        """Rich/Textual markup for the two-row footer bar.

        The active view is highlighted with an amber chip (not just ``*``);
        context bindings live on the second row in warm grey.  On narrow
        terminals (<100 cols) only the essential keys stay visible and the
        full list remains available via ``?``.
        """
        tabs: list[str] = []
        for key, view in self.numbered.items():
            label = VIEW_LABELS[view]
            if view is current:
                tabs.append(
                    f"[bold {BACKGROUND} on {ACCENT}] {key} {label} [/]"
                )
            else:
                tabs.append(f"[{INFO}]{key}[/] [{TEXT_SOFT}]{label}[/]")
        hints: list[str] = []
        if current is not None:
            for binding in self.context_bindings(current, available=available):
                item = self._compact(binding)
                if item is not None:
                    key, desc = item
                    hints.append(
                        f"[{ACCENT}]{key}[/] [{TEXT_DIM}]{desc}[/]"
                    )
        for binding in self.global_bindings:
            item = self._compact(binding)
            if item is not None:
                key, desc = item
                hints.append(f"[{ACCENT}]{key}[/] [{TEXT_DIM}]{desc}[/]")
        full_markup = "  ".join(tabs) + "\n" + "   ".join(hints)
        plain_full = re.sub(r"\[[^\]]*\]", "", full_markup)
        plain_full = "\n".join(line.strip() for line in plain_full.splitlines())
        narrow = width is not None and current is not None and (
            width < 100 or max(
                (len(line) for line in plain_full.splitlines()), default=0
            ) > width
        )
        if not narrow:
            return full_markup

        assert width is not None and current is not None
        _plain_tabs, markup_tabs = self._narrow_tab_tokens(
            current, width, reserve=6
        )
        tab_plain = re.sub(
            r"\[[^\]]*\]", "", "  ".join(markup_tabs)
        )
        selected = self._select_narrow_hints(
            current,
            available,
            width,
            used_width=len(tab_plain),
        )
        hint_markup = "   ".join(
            f"[{ACCENT}]{key}[/] [{TEXT_DIM}]{desc}[/]"
            for key, desc in selected
        )
        return "  ".join(markup_tabs) + "\n" + hint_markup

    def help_sections(
        self, current: View | None = None
    ) -> list[tuple[str, list[tuple[str, str]]]]:
        """Structured help content shared by plain and Textual renderers."""
        context_actions: set[str] = set()
        if current is not None:
            context_actions = {
                binding.action for binding in self.context_bindings(current)
            }
        sections: list[tuple[str, list[tuple[str, str]]]] = []
        if current is not None:
            sections.append(
                (
                    f"Keys in this view ({VIEW_LABELS[current]})",
                    [
                        (binding.key, binding.description)
                        for binding in self.context_bindings(current)
                    ],
                )
            )
        sections.append(
            (
                "Views",
                [
                    (
                        key,
                        f"{VIEW_LABELS[view]}{'  *' if view is current else ''}",
                    )
                    for key, view in self.numbered.items()
                ],
            )
        )
        sections.append(
            (
                "Navigation",
                [
                    (
                        binding.key,
                        binding.description
                        + (
                            "  *"
                            if binding.action in context_actions
                            else ""
                        ),
                    )
                    for binding in self.navigation_bindings
                ],
            )
        )
        sections.append(
            (
                "Controls (policy engine; no TUI shortcuts)",
                [
                    (
                        binding.key,
                        binding.description
                        + (
                            "  *"
                            if binding.action in context_actions
                            else ""
                        ),
                    )
                    for binding in self.control_bindings
                ],
            )
        )
        sections.append(
            (
                "Global",
                [
                    (binding.key, binding.description)
                    for binding in self.global_bindings
                ],
            )
        )
        return sections

    def help_lines(self, current: View | None = None) -> list[str]:
        """All key bindings, with the current view's keys marked and grouped."""
        lines = ["Key bindings"]
        if current is not None:
            lines.append(
                f"Current view: {VIEW_LABELS[current]} (keys for this view are marked *)"
            )
        lines.append("")
        for title, rows in self.help_sections(current):
            lines.append(title)
            for key, description in rows:
                lines.append(f"  {key:<11} {description}")
            lines.append("")
        while lines and not lines[-1].strip():
            lines.pop()
        return lines


KEYMAP = Keymap()


def footer_hints(
    current: View | None = None,
    *,
    available: set[str] | None = None,
    width: int | None = None,
) -> str:
    return KEYMAP.footer_hints(current, available=available, width=width)
