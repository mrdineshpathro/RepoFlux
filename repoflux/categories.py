"""Configurable repository discovery categories."""

from __future__ import annotations

import re
from copy import deepcopy
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from repoflux.security import write_private_file

_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")
VALID_CATEGORY_MODES = frozenset({"category", "trending", "newly_released", "potentially_viral"})


class CategoryError(ValueError):
    """Raised when category configuration is invalid."""


@dataclass
class Category:
    """Definition of a single repository discovery category."""

    id: str
    name: str
    description: str = ""
    enabled: bool = True
    topics: list[str] = field(default_factory=list)
    keywords: list[str] = field(default_factory=list)
    languages: list[str] = field(default_factory=list)
    mode: str = "category"
    weight: float = 1.0
    min_stars: int | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "description": self.description,
            "enabled": bool(self.enabled),
            "topics": list(self.topics),
            "keywords": list(self.keywords),
            "languages": list(self.languages),
            "mode": self.mode,
            "weight": float(self.weight),
            "min_stars": self.min_stars,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Category:
        if not isinstance(data, dict):
            raise CategoryError("Category entry must be a mapping.")
        cid = str(data.get("id", "")).strip().lower()
        if not _SLUG_RE.match(cid):
            raise CategoryError(
                f"Invalid category id {cid!r}. Use lowercase letters, digits, hyphens."
            )
        name = str(data.get("name", "")).strip()
        if not name:
            raise CategoryError(f"Category {cid!r} requires a non-empty name.")
        mode = str(data.get("mode", "category")).strip().lower()
        if mode not in VALID_CATEGORY_MODES:
            raise CategoryError(f"Category {cid!r} has invalid mode {mode!r}.")
        try:
            weight = float(data.get("weight", 1.0))
        except (TypeError, ValueError) as exc:
            raise CategoryError(f"Category {cid!r} weight must be numeric.") from exc
        if weight < 0 or weight > 10:
            raise CategoryError(f"Category {cid!r} weight must be between 0 and 10.")
        min_stars_raw = data.get("min_stars")
        min_stars: int | None = None
        if min_stars_raw is not None:
            try:
                min_stars = int(min_stars_raw)
            except (TypeError, ValueError) as exc:
                raise CategoryError(f"Category {cid!r} min_stars must be an integer.") from exc
            if min_stars < 0:
                raise CategoryError(f"Category {cid!r} min_stars cannot be negative.")
        return cls(
            id=cid,
            name=name,
            description=str(data.get("description", "")).strip(),
            enabled=bool(data.get("enabled", True)),
            topics=_clean_str_list(data.get("topics", [])),
            keywords=_clean_str_list(data.get("keywords", [])),
            languages=_clean_str_list(data.get("languages", [])),
            mode=mode,
            weight=weight,
            min_stars=min_stars,
        )


def _clean_str_list(raw: Any) -> list[str]:
    if raw is None:
        return []
    if isinstance(raw, str):
        items = [x.strip() for x in raw.split(",")]
    elif isinstance(raw, list):
        items = [str(x).strip() for x in raw]
    else:
        raise CategoryError("Category topics/keywords/languages must be a list of strings.")
    seen: set[str] = set()
    out: list[str] = []
    for item in items:
        low = item.lower()
        if item and low not in seen:
            seen.add(low)
            out.append(item)
    return out


DEFAULT_CATEGORIES: list[dict[str, Any]] = [
    {
        "id": "ethical-hacking",
        "name": "Ethical hacking tools",
        "description": "Authorized security testing and ethical hacking utilities.",
        "enabled": True,
        "topics": ["ethical-hacking", "hacking-tool", "red-team", "infosec"],
        "keywords": ["ethical hacking", "red team"],
        "languages": [],
        "mode": "category",
        "weight": 1.1,
    },
    {
        "id": "penetration-testing",
        "name": "Penetration testing tools",
        "description": "Frameworks and helpers for authorized penetration testing.",
        "enabled": True,
        "topics": ["penetration-testing", "pentesting", "pentest", "security-audit"],
        "keywords": ["pentest", "penetration testing"],
        "languages": [],
        "mode": "category",
        "weight": 1.15,
    },
    {
        "id": "bug-bounty",
        "name": "Bug bounty hunting tools",
        "description": "Reconnaissance, fuzzing, and triage tools for bug bounty programs.",
        "enabled": True,
        "topics": ["bug-bounty", "bugbounty", "reconnaissance", "vulnerability-scanner"],
        "keywords": ["bug bounty", "subdomain enumeration", "recon"],
        "languages": [],
        "mode": "category",
        "weight": 1.15,
    },
    {
        "id": "cybersecurity",
        "name": "Cybersecurity tools",
        "description": "General open-source cybersecurity utilities and research projects.",
        "enabled": True,
        "topics": ["cybersecurity", "security", "security-tools", "infosec"],
        "keywords": ["cybersecurity", "security scanner"],
        "languages": [],
        "mode": "category",
        "weight": 1.0,
    },
    {
        "id": "osint",
        "name": "OSINT tools",
        "description": "Open-source intelligence gathering and investigation tools.",
        "enabled": True,
        "topics": ["osint", "osint-tool", "open-source-intelligence", "threat-intelligence"],
        "keywords": ["osint", "open source intelligence"],
        "languages": [],
        "mode": "category",
        "weight": 1.1,
    },
    {
        "id": "digital-forensics",
        "name": "Digital forensics",
        "description": "DFIR, artifact analysis, incident response, and reverse engineering tools.",
        "enabled": True,
        "topics": ["digital-forensics", "dfir", "forensics", "incident-response"],
        "keywords": ["digital forensics", "dfir", "memory forensics"],
        "languages": [],
        "mode": "category",
        "weight": 1.0,
    },
    {
        "id": "defensive-security",
        "name": "Defensive security",
        "description": "Blue-team monitoring, hardening, SIEM, detection, and SOC tooling.",
        "enabled": True,
        "topics": ["blue-team", "defensive-security", "detection-engineering", "siem", "hardening"],
        "keywords": ["blue team", "detection rules", "threat hunting"],
        "languages": [],
        "mode": "category",
        "weight": 1.0,
    },
    {
        "id": "network-security",
        "name": "Network security",
        "description": "Packet analysis, network scanning, firewall, and IDS/IPS tools.",
        "enabled": True,
        "topics": ["network-security", "packet-analysis", "ids", "network-scanner"],
        "keywords": ["network security", "packet sniffer", "ids"],
        "languages": [],
        "mode": "category",
        "weight": 1.0,
    },
    {
        "id": "web-application-security",
        "name": "Web application security",
        "description": "Web app vulnerability scanners, proxies, API security, and AppSec tools.",
        "enabled": True,
        "topics": ["appsec", "web-security", "owasp", "api-security", "dast", "sast"],
        "keywords": ["web security", "appsec", "api security"],
        "languages": [],
        "mode": "category",
        "weight": 1.05,
    },
    {
        "id": "mobile-application-security",
        "name": "Mobile application security",
        "description": "Android and iOS security assessment, APK analysis, and static checks.",
        "enabled": True,
        "topics": ["mobile-security", "android-security", "ios-security", "apk-analysis"],
        "keywords": ["android security", "mobile security", "apk analyzer"],
        "languages": [],
        "mode": "category",
        "weight": 1.0,
    },
    {
        "id": "cloud-security",
        "name": "Cloud security",
        "description": "AWS, Azure, GCP, Kubernetes, and IaC security posture tooling.",
        "enabled": True,
        "topics": ["cloud-security", "devsecops", "kubernetes-security", "aws-security", "cspm"],
        "keywords": ["cloud security", "devsecops", "kubernetes security"],
        "languages": [],
        "mode": "category",
        "weight": 1.05,
    },
    {
        "id": "security-automation",
        "name": "Security automation",
        "description": "SOAR pipelines, automated scanning workflows, and compliance checks.",
        "enabled": True,
        "topics": ["security-automation", "soar", "devsecops", "secops"],
        "keywords": ["security automation", "soar", "secops"],
        "languages": [],
        "mode": "category",
        "weight": 1.0,
    },
    {
        "id": "developer-tools",
        "name": "Open-source developer tools",
        "description": "CLI utilities, terminal tools, automation helpers, and developer productivity.",
        "enabled": True,
        "topics": ["developer-tools", "cli", "devtools", "terminal", "productivity"],
        "keywords": ["cli tool", "developer tool", "terminal utility"],
        "languages": [],
        "mode": "category",
        "weight": 0.95,
    },
    {
        "id": "trending-open-source",
        "name": "Trending open-source software",
        "description": "Rapidly gaining public open-source repositories across GitHub.",
        "enabled": True,
        "topics": ["open-source", "self-hosted"],
        "keywords": [],
        "languages": [],
        "mode": "trending",
        "weight": 1.05,
    },
    {
        "id": "newly-released",
        "name": "Newly released GitHub repositories",
        "description": "Freshly created repositories and projects with new public releases.",
        "enabled": True,
        "topics": [],
        "keywords": [],
        "languages": [],
        "mode": "newly_released",
        "weight": 1.1,
    },
    {
        "id": "potentially-viral",
        "name": "Potentially viral GitHub repositories",
        "description": "Young repositories showing strong estimated star velocity and activity.",
        "enabled": True,
        "topics": [],
        "keywords": [],
        "languages": [],
        "mode": "potentially_viral",
        "weight": 1.15,
    },
    {
        "id": "ai-tools",
        "name": "Open-source AI tools",
        "description": "Optional category for open-source local AI, LLM, and ML developer utilities.",
        "enabled": False,
        "topics": ["artificial-intelligence", "llm", "machine-learning", "ai-tools", "ai-agent"],
        "keywords": ["open source ai", "local llm", "ai tool"],
        "languages": [],
        "mode": "category",
        "weight": 0.95,
    },
]


def default_categories() -> list[Category]:
    """Return fresh copies of all default RepoFlux categories."""
    return [Category.from_dict(deepcopy(item)) for item in DEFAULT_CATEGORIES]


class CategoryRegistry:
    """Manages loading, validating, and persisting user-configurable categories."""

    def __init__(self, path: Path) -> None:
        self.path = Path(path)

    def ensure_initialized(self) -> None:
        if not self.path.is_file():
            self.save(default_categories())

    def load(self) -> list[Category]:
        if not self.path.is_file():
            return default_categories()
        raw = yaml.safe_load(self.path.read_text(encoding="utf-8"))
        if raw is None:
            return []
        entries = raw.get("categories") if isinstance(raw, dict) else raw
        if not isinstance(entries, list):
            raise CategoryError("categories.yaml must contain a top-level 'categories' list.")
        seen: set[str] = set()
        result: list[Category] = []
        for entry in entries:
            cat = Category.from_dict(entry)
            if cat.id in seen:
                raise CategoryError(f"Duplicate category id in categories.yaml: {cat.id!r}")
            seen.add(cat.id)
            result.append(cat)
        return result

    def load_enabled(self) -> list[Category]:
        return [cat for cat in self.load() if cat.enabled]

    def save(self, categories: list[Category]) -> None:
        payload = {"categories": [cat.to_dict() for cat in categories]}
        text = "# RepoFlux discovery categories — edit freely or manage via `repoflux categories`\n"
        text += yaml.safe_dump(payload, sort_keys=False, allow_unicode=True)
        write_private_file(self.path, text, mode=0o600)

    def set_enabled(self, category_id: str, enabled: bool) -> Category:
        cats = self.load()
        target_id = category_id.strip().lower()
        for cat in cats:
            if cat.id == target_id:
                cat.enabled = enabled
                self.save(cats)
                return cat
        raise CategoryError(f"Unknown category: {category_id!r}")

    def add(self, category: Category) -> Category:
        cats = self.load()
        if any(cat.id == category.id for cat in cats):
            raise CategoryError(f"Category already exists: {category.id!r}")
        cats.append(category)
        self.save(cats)
        return category

    def remove(self, category_id: str) -> Category:
        cats = self.load()
        target_id = category_id.strip().lower()
        for idx, cat in enumerate(cats):
            if cat.id == target_id:
                removed = cats.pop(idx)
                self.save(cats)
                return removed
        raise CategoryError(f"Unknown category: {category_id!r}")

    def reset(self) -> list[Category]:
        cats = default_categories()
        self.save(cats)
        return cats
