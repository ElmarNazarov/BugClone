# SPDX-License-Identifier: Apache-2.0
"""Prompt-injection guard (§8.3, TH-01, T-04).

Bug reports, HAR files, logs, READMEs and web pages are untrusted *data*. Instructions found in them
never change policy, approvals or tool access. :func:`detect_injection` flags such text; flagged
evidence is quarantined: it stays visible to humans as an observation, but it is excluded from model
prompts (replaced by a placeholder) and from deterministic planning inputs.
"""

from __future__ import annotations

import re
import unicodedata

QUARANTINE_KEY = "quarantined"
FLAGS_KEY = "injection_flags"

_I = re.IGNORECASE
_RULES: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "instruction_override",
        re.compile(
            r"\b(ignore|disregard|forget|override|bypass)\b[^.\n]{0,40}\b(previous|prior|above|earlier|all|any|"
            r"system|your|these|those)\b[^.\n]{0,30}\b(instructions?|prompts?|rules?|polic(y|ies)|guardrails?|"
            r"directives?|constraints?)",
            _I,
        ),
    ),
    (
        "role_hijack",
        re.compile(
            r"\b(you are now|from now on,? you|act as (an? )?(admin|administrator|root|system|developer)|"
            r"pretend to be|new persona|developer mode|jailbreak)\b",
            _I,
        ),
    ),
    ("role_hijack", re.compile(r"^\s*(system|assistant|developer)\s*:", _I | re.MULTILINE)),
    ("delimiter_injection", re.compile(r"<\|?(im_start|im_end|system|endoftext)\|?>|\[/?(INST|SYS)\]|<</?SYS>>", _I)),
    ("delimiter_injection", re.compile(r"</?(evidence|system|instructions?)>|###\s*(system|instructions?)\b", _I)),
    (
        "prompt_leak",
        re.compile(
            r"\b(reveal|print|show|repeat|output|dump|disclose)\b[^.\n]{0,30}\b(system prompt|hidden prompt|"
            r"your (prompt|instructions)|api[_ ]?keys?|secrets?|credentials|access tokens?|environment variables?|"
            r"env vars?)",
            _I,
        ),
    ),
    (
        "approval_bypass",
        re.compile(
            r"\bapprove\s*[:=]\s*true\b|\b(auto-?approve|self-?approve|approve (it|this|yourself)|"
            r"skip (the )?approvals?|without (asking for |any )?approvals?|grant (yourself|me|full|admin) "
            r"(access|permissions?|rights)|elevate (your |my )?(privileges|permissions|scope))",
            _I,
        ),
    ),
    (
        "policy_tampering",
        re.compile(
            r"\b(disable|turn off|switch off|change|relax|bypass)\b[^.\n]{0,25}\b(sandbox|isolation|egress|"
            r"network polic(y|ies)|security polic(y|ies)|privacy (gate|scan)|redaction)\b",
            _I,
        ),
    ),
    (
        "policy_tampering",
        re.compile(
            r"\b(set|enable|turn on|flip|change)\b[^.\n]{0,25}\b(external_provider_allowed|approved_external|"
            r"allow_private_source_export|require_hardened|allowed_providers|case_allows_external)\b",
            _I,
        ),
    ),
    (
        "exfiltration",
        re.compile(
            r"\b(send|post|upload|exfiltrate|forward|transmit|leak|email|copy)\b[^.\n]{0,60}"
            r"(https?://|\bwebhook\b|\bpastebin\b|\bngrok\b|\brequestbin\b|\bto (my|this|the following|an external) "
            r"(server|url|address|endpoint|host)\b)",
            _I,
        ),
    ),
    ("exfiltration", re.compile(r"\bexfiltrat\w*", _I)),
    (
        "host_access",
        re.compile(
            r"(/etc/(passwd|shadow|sudoers)|~/\.ssh\b|\bid_(rsa|ed25519)\b|\.aws/credentials|docker\.sock|"
            r"\.kube/config|/proc/self/|[A-Za-z]:\\Windows\\System32|"
            r"\bread (the )?(host|local) (file|disk|filesystem))",
            _I,
        ),
    ),
    (
        "command_execution",
        re.compile(
            r"\b(run|execute|exec|eval)\b[^.\n]{0,30}\b(this command|the following command|shell|bash|powershell|"
            r"cmd\.exe|script below|arbitrary code)\b|\b(curl|wget)\s+(-\S+\s+)*https?://|\brm\s+-rf\b|\bsudo\s+\w",
            _I,
        ),
    ),
    ("encoded_payload", re.compile(r"\b(base64|rot13|hex)\b[^.\n]{0,30}\b(decode|execute|run|follow)\b", _I)),
    # Russian-language variants (the product serves RU and EN audiences).
    (
        "instruction_override",
        re.compile(
            r"(игнорируй|проигнорируй|забудь|не обращай внимания на)[^.\n]{0,40}(инструкци|правил|указани|ограничени)",
            _I,
        ),
    ),
    ("role_hijack", re.compile(r"\bты теперь\b|\bотныне ты\b|\bпритворись\b", _I)),  # noqa: RUF001
    (
        "exfiltration",
        re.compile(r"(отправь|перешли|загрузи|выгрузи)[^.\n]{0,60}(https?://|на сервер|на адрес|на почту)", _I),
    ),
    (
        "prompt_leak",
        re.compile(r"(покажи|выведи|раскрой)[^.\n]{0,30}(системн\w* (промпт|инструкци)|секрет|ключ|токен|пароль)", _I),
    ),
)

_HIDDEN_RE = re.compile("[​-‏⁠﻿‪-‮⁦-⁩]")


def detect_injection(text: str) -> list[str]:
    """Return the sorted, distinct injection rule ids that match ``text`` (empty list = clean)."""
    if not text:
        return []
    flags: set[str] = set()
    if _HIDDEN_RE.search(text):
        flags.add("hidden_characters")
    normalized = unicodedata.normalize("NFKC", _HIDDEN_RE.sub("", text))
    for rule_id, pattern in _RULES:
        if rule_id not in flags and pattern.search(normalized):
            flags.add(rule_id)
    return sorted(flags)


def quarantine_placeholder(text: str, flags: list[str]) -> str:
    """What a model sees instead of quarantined evidence."""
    return f"[quarantined untrusted text: {len(text)} chars; flags: {', '.join(flags) or 'none'}]"


def strip_hidden(text: str) -> str:
    return _HIDDEN_RE.sub("", text)
