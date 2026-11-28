"""The shape of the app a spec asks for, and who may do what to each entity (KAN-263, KAN-265).

Before this module the platform could build one shape only: JWT accounts + entity CRUD + a login-gated dashboard.
A bakery website (prod run 1fad9473) "completed" with every one of its 24 routes behind a login, so a visitor could
not read the menu or send the contact form. The shape is now decided once, in p01 (model answer, then keyword and
entity heuristics as the fallback, with the reason recorded), carried in the spec and in domain_ir.json, and every
generator reads it from here:

  marketing_site           content pages (+ optional public forms), no user accounts; 0 entities is valid
  content_site_with_admin  public read of content entities, public create for forms (contact, booking, order),
                           an admin login manages everything
  saas_app                 the login-gated app (the previous only shape; the default)
  internal_tool            login-gated, staff only
  agent_app                login-gated chat UI over /api/agent

The access policy is per entity and per action: "public" | "authenticated" | [roles]. An entity or action the policy
does not mention keeps the generator's login-gated role model, so saas_app output is unchanged.
"""
from __future__ import annotations

import logging
import re
from typing import Any, Dict, Iterable, List, Optional, Tuple

logger = logging.getLogger(__name__)

MARKETING_SITE = "marketing_site"
CONTENT_SITE = "content_site_with_admin"
SAAS_APP = "saas_app"
INTERNAL_TOOL = "internal_tool"
AGENT_APP = "agent_app"
APP_SHAPES = (MARKETING_SITE, CONTENT_SITE, SAAS_APP, INTERNAL_TOOL, AGENT_APP)
DEFAULT_SHAPE = SAAS_APP

# The ONE name of the landing-page flag. p01 used to write requires_landing_page while p05 read has_landing_page,
# so no landing page was ever generated from a spec (KAN-265).
LANDING_PAGE_KEY = "has_landing_page"

PUBLIC = "public"
AUTHENTICATED = "authenticated"
ACTIONS = ("read", "create", "update", "delete")
ADMIN_ONLY = ["admin"]

# Visitors of these shapes are anonymous: content is public and there is no self sign-up.
PUBLIC_SHAPES = frozenset({MARKETING_SITE, CONTENT_SITE})
# Shapes that are complete with no entity at all (a brochure site; a chat agent).
ZERO_ENTITY_SHAPES = frozenset({MARKETING_SITE, AGENT_APP})

# Values the gateway fills in when the requester said nothing; a model answer may replace them (KAN-265:
# the gateway's domain="general" used to override the model's classification).
GATEWAY_DEFAULTS: Dict[str, Any] = {"domain": "general", "app_shape": ""}

# Entities a visitor submits (public create, admin reads) — matched on the name/table words.
_FORM_WORDS = frozenset({
    "contact", "contacts", "message", "messages", "inquiry", "inquiries", "enquiry", "enquiries", "booking",
    "bookings", "reservation", "reservations", "appointment", "appointments", "order", "orders", "signup",
    "signups", "subscriber", "subscribers", "newsletter", "feedback", "application", "applications", "request",
    "requests", "quote", "quotes", "rsvp", "rsvps", "registration", "registrations", "lead", "leads",
    "submission", "submissions",
})

_AGENT_WORDS = ("ai agent", "agentic", "chatbot", "chat bot", "ai assistant", "virtual assistant", "llm agent",
                "tool-using", "tool use", "conversational agent", "answers questions with tools")
_INTERNAL_WORDS = ("internal tool", "internal dashboard", "back office", "back-office", "backoffice",
                   "admin panel", "staff only", "employees only", "for our staff", "for our team only")
_SITE_WORDS = ("website", "web site", "landing page", "homepage", "home page", "marketing site", "brochure",
               "portfolio", "one-page", "single page site", "static site", "online presence")
_ACCOUNT_WORDS = ("sign up", "signup", "sign-up", "log in", "login", "user account", "accounts", "members area",
                  "member portal", "customer portal", "my orders", "subscription", "saas", "multi-tenant",
                  "workspace", "team members", "tracker", "dashboard for")

_BUILD_TYPE_KEYWORDS: Tuple[Tuple[str, Tuple[str, ...]], ...] = (
    ("kanban", ("kanban", "sprint board", "task board", "drag and drop board")),
    ("calendar", ("calendar", "schedule", "scheduling", "appointment", "booking", "reservation")),
    ("realtime", ("real-time", "realtime", "live update", "live updates")),
    ("websocket", ("websocket", "live chat", "collaboration")),
    ("erp", ("erp", "procurement", "purchase order", "approval workflow", "requisition")),
    ("feature_flags", ("feature flag", "feature flags", "feature toggle")),
    ("social_graph", ("social network", "activity feed", "followers", "social media")),
    ("iot_timeseries", ("iot", "internet of things", "sensor", "telemetry")),
    ("stripe", ("stripe", "billing", "checkout", "payment processing")),
)


def _words(entity: Any) -> set:
    """The lower-case words of an entity's name and table ("ContactMessage" / "contact_messages")."""
    if isinstance(entity, dict):
        name, table = str(entity.get("name") or ""), str(entity.get("table") or "")
    else:
        name, table = str(getattr(entity, "name", entity) or ""), str(getattr(entity, "table", "") or "")
    split = re.sub(r"(?<!^)(?=[A-Z])", " ", name).lower().split() + re.split(r"[_\W]+", table.lower())
    return {w for w in split if w}


def entity_name(entity: Any) -> str:
    return str(entity.get("name") or entity.get("table") or "") if isinstance(entity, dict) else str(
        getattr(entity, "name", entity) or "")


def is_form_entity(entity: Any) -> bool:
    """A visitor creates rows of this entity (contact message, booking, order); the public never lists them."""
    return bool(_words(entity) & _FORM_WORDS)


def normalise_shape(value: Any) -> str:
    v = str(value or "").strip().lower().replace("-", "_").replace(" ", "_")
    aliases = {"content_site": CONTENT_SITE, "website": CONTENT_SITE, "marketing": MARKETING_SITE,
               "static_site": MARKETING_SITE, "landing_page": MARKETING_SITE, "saas": SAAS_APP, "app": SAAS_APP,
               "internal": INTERNAL_TOOL, "agent": AGENT_APP, "agentic": AGENT_APP, "chatbot": AGENT_APP}
    v = aliases.get(v, v)
    return v if v in APP_SHAPES else ""


def classify_app_shape(raw_input: str, model_shape: Any = None, entities: Iterable[Any] = (),
                       explicit_shape: Any = None) -> Tuple[str, str]:
    """(shape, reason). The requester's explicit value wins, then the model's answer, then keyword heuristics.

    The model's answer is corrected when the entities contradict it: a "marketing site" with content entities
    (menu items) is a content site with an admin; a content site with no entity at all is a marketing site.
    """
    ents = list(entities or [])
    explicit = normalise_shape(explicit_shape)
    if explicit:
        return explicit, f"set explicitly by the requester ({explicit})"
    model = normalise_shape(model_shape)
    if model:
        shape, reason = model, f"model classified the request as {model}"
    else:
        shape, reason = _heuristic_shape(raw_input or "", ents)
    content = [e for e in ents if not is_form_entity(e)]
    if shape == MARKETING_SITE and content:
        shape = CONTENT_SITE
        reason += f"; corrected to {CONTENT_SITE}: the spec has content entities ({', '.join(map(entity_name, content[:3]))}) an admin must manage"
    elif shape == CONTENT_SITE and not ents:
        shape = MARKETING_SITE
        reason += f"; corrected to {MARKETING_SITE}: the spec has no entity to manage"
    return shape, reason


def _heuristic_shape(raw_input: str, entities: List[Any]) -> Tuple[str, str]:
    raw = raw_input.lower()
    hit = lambda words: next((w for w in words if w in raw), "")  # noqa: E731
    if hit(_AGENT_WORDS):
        return AGENT_APP, f"keyword '{hit(_AGENT_WORDS)}' in the request (no model classification)"
    if hit(_INTERNAL_WORDS):
        return INTERNAL_TOOL, f"keyword '{hit(_INTERNAL_WORDS)}' in the request (no model classification)"
    site, accounts = hit(_SITE_WORDS), hit(_ACCOUNT_WORDS)
    if site and not accounts:
        if entities and any(not is_form_entity(e) for e in entities):
            return CONTENT_SITE, f"keyword '{site}' and content entities, no account keywords (no model classification)"
        return MARKETING_SITE, f"keyword '{site}' and no content entities or account keywords (no model classification)"
    return DEFAULT_SHAPE, "no website/agent/internal-tool signal (no model classification): login-gated app"


_TENANT_WORDS = ("tenant", "multi-tenant", "per company", "per org", "organisation", "organization", "b2b",
                 "each customer", "per client")


def has_account_signal(raw_input: str) -> str:
    """The first account/tenant keyword in the request ('' = none)."""
    raw = (raw_input or "").lower()
    return next((w for w in _ACCOUNT_WORDS + _TENANT_WORDS if w in raw), "")


def has_landing_page(shape: str, flag: Any = False) -> bool:
    """A public site always opens on its landing page; other shapes only when the spec asks for one."""
    return shape in PUBLIC_SHAPES or bool(flag)


def default_access_policy(shape: str, entities: Iterable[Any]) -> Dict[str, Dict[str, Any]]:
    """Per-entity access for a shape. Login-gated shapes return {}: the generator's role model applies unchanged."""
    if shape not in PUBLIC_SHAPES:
        return {}
    policy: Dict[str, Dict[str, Any]] = {}
    for e in entities or []:
        name = entity_name(e)
        if not name or name == "User" or is_private_entity(e):      # accounts/credentials keep the role model
            continue
        if is_form_entity(e):        # a visitor submits it, only the admin reads and manages submissions
            policy[name] = {"read": list(ADMIN_ONLY), "create": PUBLIC, "update": list(ADMIN_ONLY), "delete": list(ADMIN_ONLY)}
        else:                        # content the visitor reads, the admin edits
            policy[name] = {"read": PUBLIC, "create": list(ADMIN_ONLY), "update": list(ADMIN_ONLY), "delete": list(ADMIN_ONLY)}
    return policy


def action_access(policy: Optional[Dict[str, Any]], entity: str, action: str) -> Any:
    """The policy value for one entity action (matched case-insensitively), or None when the policy is silent."""
    for name, actions in (policy or {}).items():
        if str(name).lower() == str(entity).lower() and isinstance(actions, dict):
            return actions.get(action)
    return None


def public_actions(policy: Optional[Dict[str, Any]], entity: str) -> List[str]:
    return [a for a in ACTIONS if action_access(policy, entity, a) == PUBLIC]


def needs_backend(shape: str, entity_count: int) -> bool:
    """A marketing site with no form has nothing to serve but /health: no database, no accounts."""
    return not (shape == MARKETING_SITE and entity_count == 0)


def derive_build_types(raw_input: str, shape: str, existing: Iterable[str] = ()) -> List[str]:
    """The feature build types (kanban, calendar, agentic_ai, ...) the request implies.

    They used to be read (p04a pattern_injector, p05 domain_pages) but never written, so those pages were unreachable.
    A public site gets none of the dashboard feature pages: its visitors have no app to use them in.
    """
    out = {str(b) for b in (existing or []) if b}
    if shape == AGENT_APP:
        out.add("agentic_ai")
    if shape not in PUBLIC_SHAPES:
        raw = (raw_input or "").lower()
        for build_type, words in _BUILD_TYPE_KEYWORDS:
            if any(w in raw for w in words):
                out.add(build_type)
    return sorted(out)


_INTERNAL_EXACT = frozenset({"owner_id", "user_id", "created_by", "updated_by", "created_by_id", "updated_by_id",
                             "author_id", "assigned_to", "assignee_id", "org_id", "tenant_id", "ip_address",
                             "internal_notes", "admin_notes"})
_INTERNAL_PARTS = ("password", "hash", "secret", "token", "api_key", "apikey", "ssn", "email", "phone")


def internal_field_names(fields: Iterable[Any]) -> List[str]:
    """Fields a PUBLIC response must never carry: owner/tenant ids, people's emails/phones, credentials."""
    out = []
    for f in fields or []:
        name = str(f.get("name") if isinstance(f, dict) else getattr(f, "name", "")).lower()
        ftype = str(f.get("type") if isinstance(f, dict) else getattr(f, "type", "")).lower()
        ref = str(f.get("ref_entity") if isinstance(f, dict) else getattr(f, "ref_entity", "") or "").lower()
        if (name in _INTERNAL_EXACT or name.endswith("_by") or any(p in name for p in _INTERNAL_PARTS)
                or ftype in ("email", "phone", "password") or ref in ("user", "users")):
            out.append(name)
    return out


_WORKFLOW_FIELDS = frozenset({"status", "state", "stage", "approved", "is_approved", "verified", "is_verified",
                              "published", "is_published", "featured", "is_featured", "priority", "paid", "is_paid",
                              "is_active", "is_admin", "role", "confirmed", "is_confirmed", "archived", "is_archived"})
_CREDENTIAL_PARTS = ("password", "hash", "secret", "token", "api_key", "apikey", "ssn")


_MONEY_WORDS = ("price", "amount", "cost", "salary", "rate", "total", "revenue", "balance", "fee", "tax", "discount",
                "subtotal", "markup", "paid", "refund", "charge")


def is_visitor_fillable(f: Any) -> bool:
    """May an anonymous visitor set this field when submitting a form? An ALLOWLIST rule: never workflow/state fields
    (a visitor must not submit status="approved"), owner/tenant ids, references to other rows (FKs), money fields or
    credentials - the server sets those."""
    get = (lambda k: f.get(k)) if isinstance(f, dict) else (lambda k: getattr(f, k, None))
    name = str(get("name") or "").lower()
    ftype = str(get("type") or "").lower()
    ref = str(get("ref_entity") or "").lower()
    if name in ("id", "created_at", "updated_at", "deleted_at") or name in _WORKFLOW_FIELDS:
        return False
    if ftype in ("fk", "decimal", "money", "numeric") or ref or name.endswith("_id"):
        return False
    if any(w in name for w in _MONEY_WORDS):
        return False
    if name in _INTERNAL_EXACT - {"ip_address"} or name.endswith("_by") or ref in ("user", "users"):
        return False
    return not any(p in name for p in _CREDENTIAL_PARTS)


_PRIVATE_ENTITY_WORDS = frozenset({"user", "users", "account", "accounts", "credential", "credentials", "password",
                                   "passwords", "token", "tokens", "session", "sessions", "auth", "login", "role",
                                   "roles", "permission", "permissions", "apikey", "api", "key", "keys", "secret",
                                   "secrets", "admin", "admins", "member", "members"})


def is_private_entity(entity: Any) -> bool:
    """Accounts, credentials, sessions, roles: never public, whatever any policy says."""
    return bool(_words(entity) & _PRIVATE_ENTITY_WORDS)


def validate_access_policy(policy: Any, shape: str, entities: Iterable[Any]) -> Tuple[Dict[str, Dict[str, Any]], List[str]]:
    """(clean policy, problems). Only known entities and actions; "public" only in a public shape and never for a
    private entity; anything else is dropped (and reported), so the generators fall back to the role model."""
    known = {entity_name(e).lower(): e for e in entities or [] if entity_name(e)}
    clean: Dict[str, Dict[str, Any]] = {}
    problems: List[str] = []
    for name, actions in (policy or {}).items() if isinstance(policy, dict) else []:
        ent = known.get(str(name).lower())
        if ent is None or not isinstance(actions, dict):
            problems.append(f"{name}: not an entity of this app")
            continue
        for action, value in actions.items():
            if action not in ACTIONS:
                problems.append(f"{name}.{action}: unknown action")
            elif value == PUBLIC and (shape not in PUBLIC_SHAPES or is_private_entity(ent)):
                problems.append(f"{name}.{action}=public refused ({'private entity' if is_private_entity(ent) else shape})")
            elif value in (PUBLIC, AUTHENTICATED) or (isinstance(value, list) and all(isinstance(r, str) for r in value)):
                clean.setdefault(entity_name(ent), {})[action] = value
            else:
                problems.append(f"{name}.{action}: invalid value {value!r}")
    return clean, problems


def resolve_shape(data: Optional[Dict[str, Any]], ir: Any = None,
                  entities: Optional[Iterable[Any]] = None) -> Tuple[str, Dict[str, Dict[str, Any]]]:
    """(shape, access_policy) for a generator: domain_ir.json wins over the run context, defaults fill gaps."""
    data = data or {}
    ir_shape = normalise_shape(ir.get("app_shape") if isinstance(ir, dict) else getattr(ir, "app_shape", ""))
    shape = ir_shape or normalise_shape(data.get("app_shape")) or DEFAULT_SHAPE
    ir_policy = ir.get("access_policy") if isinstance(ir, dict) else getattr(ir, "access_policy", None)
    policy = ir_policy or data.get("access_policy") or {}
    ents = (list(entities) if entities is not None else None) or (
        ir.get("entities") if isinstance(ir, dict) else getattr(ir, "entities", None)) or data.get("entities") or []
    if not policy:
        policy = default_access_policy(shape, ents)
    clean, problems = validate_access_policy(policy, shape, ents)   # defence in depth: an IR edited by hand too
    if problems:
        logger.warning("access policy entries dropped: %s", problems[:6])
    return shape, clean
