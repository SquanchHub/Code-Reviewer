"""
Prompt construction and the whole-prompt token budget
(docs/design-rag.md §7.1, §7.4).

The user message wraps each source in a tag named after its resource type,
with escaped attributes and text, so a retrieved document can't close its own
tag or forge another one. That is an injection *defense*, not a guarantee
(§7.1). The system prompt is always the caller's literal text.

The budget covers everything Ollama counts against `num_ctx`: the Qwen2.5 chat
template, the system prompt, the wrappers, the escaped question and every
complete tagged source, counted with the generator's own tokenizer:

    prompt_tokens + RAG_NUM_PREDICT + RAG_PROMPT_MARGIN_TOKENS <= RAG_NUM_CTX

A source that doesn't fit is skipped, never cut; the question is never
truncated (§7.4). `RAG_PROMPT_MARGIN_TOKENS` absorbs differences between this
rendering and Ollama's [VERIFY M11].
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from ...config import settings
from .tokenization import GENERATOR_TOKENIZER, load_tokenizer

# Tag name per resource type: the same names as eval/ground_truth.json (§9.1).
RESOURCE_TAGS = frozenset(
    {"syllabus", "schedule", "repo_markdown", "repo_pdf", "historical_qa"}
)

_CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f]")


class PromptTooLong(Exception):
    """The prompt can't fit `num_ctx` (§7.4).

    `reason` is `fixed_parts` (the system prompt and question alone leave no
    room) or `no_source_fits` (a matched question, but no source fits beside
    them).
    """

    def __init__(self, reason: str, prompt_tokens: int | None = None):
        super().__init__(reason)
        self.reason = reason
        self.prompt_tokens = prompt_tokens


def escape_text(text: str) -> str:
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def escape_attr(value: object) -> str:
    return escape_text(_CONTROL.sub("", str(value))).replace('"', "&quot;")


def tagged_element(meta: Mapping[str, Any], text: str) -> str:
    """One source as a complete tagged element (§7.1)."""
    tag = meta["resource_type"]
    if tag not in RESOURCE_TAGS:
        raise ValueError(f"unknown resource type {tag!r}")
    attrs: list[tuple[str, object]] = [("source", meta["source_url"])]
    if tag in ("syllabus", "schedule"):
        attrs.append(("section", meta.get("section_path", "")))
    elif tag == "repo_markdown":
        attrs += [
            ("path", meta.get("file_path", "")),
            ("lines", f"{meta['line_start']}-{meta['line_end']}"),
        ]
    elif tag == "repo_pdf":
        attrs += [("path", meta.get("file_path", "")), ("page", meta["page"])]
    else:
        attrs.append(("thread", meta["question_id"]))
    rendered = " ".join(f'{name}="{escape_attr(value)}"' for name, value in attrs)
    return f"<{tag} {rendered}>{escape_text(text)}</{tag}>"


def user_message(question: str, elements: Sequence[str]) -> str:
    sources = "".join(f"{element}\n" for element in elements)
    return (
        f"<context>\n{sources}</context>\n<question>{escape_text(question)}</question>"
    )


def chat_template(system_prompt: str, user: str) -> str:
    """The Qwen2.5 chat template as Ollama renders it for a system + user turn.

    We always send a system message, so Qwen's default one never appears.
    """
    return (
        f"<|im_start|>system\n{system_prompt}<|im_end|>\n"
        f"<|im_start|>user\n{user}<|im_end|>\n"
        "<|im_start|>assistant\n"
    )


def count_tokens(text: str) -> int:
    """Generator tokens; the template markers are single added tokens."""
    return len(
        load_tokenizer(GENERATOR_TOKENIZER).encode(text, add_special_tokens=False)
    )


def prompt_limit() -> int:
    """The most tokens the rendered prompt may use."""
    return (
        settings.RAG_NUM_CTX
        - settings.RAG_NUM_PREDICT
        - settings.RAG_PROMPT_MARGIN_TOKENS
    )


def fixed_tokens(system_prompt: str, question: str) -> int:
    """Tokens of everything except the sources (§7.4)."""
    return count_tokens(chat_template(system_prompt, user_message(question, [])))


def check_fixed_parts(system_prompt: str, question: str) -> int:
    """§7 step 0: raise PromptTooLong unless the fixed parts leave room.

    Depends only on the request, so it runs before retrieval and fails the
    same way whether or not the question would match.
    """
    fixed = fixed_tokens(system_prompt, question)
    if fixed > prompt_limit():
        raise PromptTooLong("fixed_parts", fixed)
    return fixed


@dataclass(frozen=True)
class BuiltPrompt:
    system: str
    user: str
    selected: list[int]  # indexes into the sources passed in, in rank order
    prompt_tokens: int
    context_tokens: int


def build_prompt(
    system_prompt: str,
    question: str,
    sources: Sequence[tuple[Mapping[str, Any], str]],
    *,
    max_sources: int | None = None,
) -> BuiltPrompt:
    """Fit sources, in rank order, into the context budget (§7 step 5, §7.4).

    Each source is taken whole or skipped; the next one is still tried. Every
    acceptance re-counts the full rendered prompt, so the result never exceeds
    `prompt_limit()` even where token counts aren't additive. Raises
    PromptTooLong if the fixed parts don't fit, or no source does.
    """
    max_sources = (
        settings.RAG_CONTEXT_MAX_SOURCES if max_sources is None else max_sources
    )
    fixed = check_fixed_parts(system_prompt, question)
    budget = min(settings.RAG_CONTEXT_MAX_TOKENS, prompt_limit() - fixed)

    elements: list[str] = []
    selected: list[int] = []
    context_tokens = 0
    prompt_tokens = fixed
    for index, (meta, text) in enumerate(sources):
        if len(selected) >= max_sources:
            break
        element = tagged_element(meta, text)
        element_tokens = count_tokens(element)
        if context_tokens + element_tokens > budget:
            continue
        trial = count_tokens(
            chat_template(system_prompt, user_message(question, [*elements, element]))
        )
        if trial > prompt_limit():
            continue
        elements.append(element)
        selected.append(index)
        context_tokens += element_tokens
        prompt_tokens = trial
    if not selected:
        raise PromptTooLong("no_source_fits", fixed)
    return BuiltPrompt(
        system=system_prompt,
        user=user_message(question, elements),
        selected=selected,
        prompt_tokens=prompt_tokens,
        context_tokens=context_tokens,
    )


def check_startup_budget() -> None:
    """§7.4 startup check: the default system prompt with an empty question
    and context, plus `RAG_NUM_PREDICT` and the margin, must fit `RAG_NUM_CTX`."""
    fixed = fixed_tokens(settings.RAG_DEFAULT_SYSTEM_PROMPT, "")
    if fixed > prompt_limit():
        raise RuntimeError(
            f"the empty prompt ({fixed} tokens) + RAG_NUM_PREDICT + "
            "RAG_PROMPT_MARGIN_TOKENS exceeds RAG_NUM_CTX (§7.4)"
        )
