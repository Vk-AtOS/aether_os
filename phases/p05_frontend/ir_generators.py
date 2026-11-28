"""
Deterministic frontend generators driven by Domain IR.

Produces:
  - Enhanced entity list (with typed fields from IR, not just column names)
  - Dashboard KPI cards from ir.dashboard_metrics (not generic stat boxes)
  - Entity pages with correct form field types (date picker, number, select, etc.)
  - TypeScript types derived from IR Aether types
  - api.ts client per entity

All structural code is generated from IR with no LLM involvement.
LLM is still called for the DomainWidget (copy/UX wording).
"""
from __future__ import annotations

from aether_os.core.codegen.table_names import resolve_ref
from aether_os.phases.p04a_backend_codegen.ir_client_fields import client_fields
from aether_os.phases.p05_frontend.dashboard_stats import stats_dashboard_tsx
from aether_os.core.domain_ir import AetherType, DomainIR, IREntity, IRField, TS_TYPE_MAP, ZOD_TYPE_MAP


# ---------------------------------------------------------------------------
# Convert DomainIR entities to the p05 entity dict format
# ---------------------------------------------------------------------------

def _field_to_input_type(f: IRField) -> str:
    """Map an IRField to HTML input type for form generation."""
    atype = f.type
    if atype in (AetherType.INTEGER, AetherType.DECIMAL):
        return "number"
    if atype == AetherType.FK:
        # FK fields render as relational select dropdowns, not bare number inputs.
        # ref_entity drives the useQuery; falls back to number input when unknown.
        return "fk-select"
    if atype == AetherType.BOOLEAN:
        return "checkbox"
    if atype in (AetherType.DATE, AetherType.DATETIME):
        return "date"
    if atype == AetherType.EMAIL:
        return "email"
    if atype == AetherType.URL:
        return "url"
    if atype in (AetherType.TEXT,):
        return "textarea"
    if atype == AetherType.ENUM:
        return "select"
    return "text"


def ir_to_p05_entities(ir: DomainIR) -> list[dict]:
    """
    Convert DomainIR entities to the dict format p05 uses internally.

    Each entity dict:
      table: str
      columns: list[str]
      fields: list[dict]  ← enhanced: includes type, input_type, enum_values, ref_entity
    """
    result = []
    for entity in ir.entities:
        columns = [f.name for f in entity.fields]
        fields = []
        for f in entity.fields:
            # For FK fields, derive ref_table so code_writer can build the endpoint.
            # If ref_entity is absent but field name ends in _id, infer entity name.
            _ref_entity = f.ref_entity or ""
            if not _ref_entity and f.type == AetherType.FK and f.name.endswith("_id"):
                _ref_entity = f.name[:-3].replace("_", " ").title().replace(" ", "")
            _ref_table = _table_of(ir.entities, _ref_entity) if _ref_entity else ""
            fields.append({
                "name": f.name,
                "type": f.type,
                "input_type": _field_to_input_type(f),
                "nullable": f.nullable,
                "unique": f.unique,
                "enum_values": f.enum_values,
                "ref_entity": _ref_entity,
                "ref_table": _ref_table,
                "label": f.name.replace("_", " ").title(),
            })
        result.append({
            "table": entity.table,
            "name": entity.name,
            "columns": columns,
            "fields": fields,
            "description": entity.description,
        })
    return result


# ---------------------------------------------------------------------------
# Dashboard KPI cards from IR metrics
# ---------------------------------------------------------------------------

def generate_ir_dashboard_stats(ir: DomainIR) -> str:
    """
    Generate the stats section of Dashboard.tsx from ir.dashboard_metrics.
    Returns a JSX fragment with one StatCard per metric.
    """
    if not ir.dashboard_metrics:
        return ""

    cards = []
    colors = ["blue", "green", "purple", "orange", "red", "teal"]
    icons = {
        "count": "Users",
        "sum": "DollarSign",
        "avg": "TrendingUp",
        "max": "ArrowUp",
        "min": "ArrowDown",
    }

    for i, metric in enumerate(ir.dashboard_metrics):
        color = colors[i % len(colors)]
        icon = icons.get(metric.aggregation, "BarChart2")
        endpoint = f"/{metric.entity.lower()}s" if metric.entity else "/data"
        cards.append(f"""  <StatCard
    title="{metric.label}"
    endpoint="{endpoint}"
    aggregation="{metric.aggregation}"
    queryHint="{metric.query_hint}"
    color="{color}"
    icon="{icon}"
  />""")

    return "\n".join(cards)


def generate_ir_dashboard_tsx(ir: DomainIR, entities: list[dict], project_name: str, domain: str = "saas",
                              route_prefix: str = "") -> str:
    """
    Generate Dashboard.tsx — storefront homepage for ecommerce, rich KPI dashboard for others.
    """
    # ── Ecommerce storefront: only for genuine commerce domains ─────────────────
    # Note: domain detection uses keyword scoring; ecommerce requires explicit
    # commerce signals (cart, sku, storefront) not just "checkout" (library false positive).
    if domain in ("ecommerce", "marketplace"):
        from aether_os.phases.p05_frontend.code_writer import generate_storefront_home
        route_map = {e["table"]: f"/{e['table']}" for e in entities}
        return generate_storefront_home(entities, route_map)

    # All other domains: stat cards read from /stats (dashboard_stats keeps every number off the page source)
    return stats_dashboard_tsx(entities, project_name, route_prefix)


# ---------------------------------------------------------------------------
# TypeScript types from IR
# ---------------------------------------------------------------------------

def _pascal(name: str) -> str:
    return "".join(part[:1].upper() + part[1:] for part in name.split("_") if part)


def generate_ir_types_ts(ir: DomainIR) -> str:
    """Generate types/index.ts with TypeScript interfaces and Zod schemas from IR.

    The interface mirrors what the backend's <Entity>Response serves: the client fields p04a exposes (client_fields:
    no credentials, each name once) plus id: number / created_at / updated_at, which p04a always generates itself
    (Integer primary key) whatever the IR says. Model-written IRs list id/created_at/updated_at as ordinary fields
    (run da281716: id as a uuid string), and emitting both made every interface declare them twice with conflicting
    types (TS2300/TS2717). The Zod create schema holds only what a client sends: no server-set columns.
    """
    lines = [
        "import { z } from 'zod';",
        "",
    ]

    for entity in ir.entities:
        name = entity.name
        fields = [f for f in client_fields(entity) if f.name.lower() not in _SERVER_SET_COLUMNS]

        # One named union per enum field (TaskStatus): model-written pages import these names.
        for f in fields:
            if f.type == AetherType.ENUM and f.enum_values:
                union = " | ".join(f"'{v}'" for v in f.enum_values)
                lines.append(f"export type {name}{_pascal(f.name)} = {union};")

        # TypeScript interface
        lines.append(f"export interface {name} {{")
        lines.append("  id: number;")
        for f in fields:
            ts_type = TS_TYPE_MAP.get(f.type, "string")
            optional = "?" if f.nullable else ""
            lines.append(f"  {f.name}{optional}: {ts_type};")
        lines.append("  created_at: string;")
        lines.append("  updated_at: string;")
        lines.append("}")
        lines.append("")

        # Zod schema for create/update
        lines.append(f"export const {name}Schema = z.object({{")
        for f in fields:
            zod = ZOD_TYPE_MAP.get(f.type, "z.string()")
            if f.type == AetherType.ENUM and f.enum_values:
                vals = ", ".join(f"'{v}'" for v in f.enum_values)
                zod = f"z.enum([{vals}])"
            if f.nullable:
                zod = f"{zod}.optional()"
            lines.append(f"  {f.name}: {zod},")
        lines.append("});")
        lines.append(f"export type {name}Create = z.infer<typeof {name}Schema>;")
        lines.append("")

    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Entity page with proper form fields
# ---------------------------------------------------------------------------

def _form_field_jsx(f: IRField, ref_data_var: str | None = None) -> str:
    """Generate a JSX form field for one IRField."""
    label = f.name.replace("_", " ").title()
    input_type = _field_to_input_type(f)
    required = "" if f.nullable else " required"

    if input_type == "textarea":
        return f"""      <div>
        <label className="block text-sm font-medium text-foreground">{label}</label>
        <textarea name="{f.name}" defaultValue={{item?.{f.name} ?? ''}}{required}
          className="mt-1 block w-full rounded-md border-input shadow-sm text-sm" rows={{3}} />
      </div>"""
    if input_type == "checkbox":
        return f"""      <div className="flex items-center gap-2">
        <input type="checkbox" name="{f.name}" defaultChecked={{item?.{f.name} ?? false}} />
        <label className="text-sm font-medium text-foreground">{label}</label>
      </div>"""
    if input_type == "select" and f.enum_values:
        options = "\n".join(
            f"          <option value='{v}'>{v.replace('_', ' ').title()}</option>"
            for v in f.enum_values
        )
        return f"""      <div>
        <label className="block text-sm font-medium text-foreground">{label}</label>
        <select name="{f.name}" defaultValue={{item?.{f.name} ?? ''}}{required}
          className="mt-1 block w-full rounded-md border-input shadow-sm text-sm">
{options}
        </select>
      </div>"""
    # FK field: render a select populated by a sibling useQuery (data var injected by caller)
    if f.type == AetherType.FK and ref_data_var:
        return f"""      <div>
        <label className="block text-sm font-medium text-foreground">{label}</label>
        <select name="{f.name}" defaultValue={{String(item?.{f.name} ?? '')}}{required}
          className="mt-1 block w-full rounded-md border-input shadow-sm text-sm">
          <option value="">— select —</option>
          {{({ref_data_var}?.items ?? {ref_data_var} ?? []).map((r: any) => (
            <option key={{r.id}} value={{r.id}}>{{r.name ?? r.title ?? r.email ?? String(r.id)}}</option>
          ))}}
        </select>
      </div>"""
    # FK field without a resolved ref (ref_entity unknown) — keep number input but
    # add a descriptive hint so users know what value is expected.
    if f.type == AetherType.FK:
        return f"""      <div>
        <label className="block text-sm font-medium text-foreground">{label}</label>
        <input type="number" name="{f.name}" defaultValue={{item?.{f.name} ?? ''}}{required}
          placeholder="Enter related record ID"
          title="Foreign key ID — enter the ID of the related record"
          className="mt-1 block w-full rounded-md border-input shadow-sm text-sm" />
      </div>"""
    # Resolve input_type: fk-select was handled above; remaining types use HTML input
    resolved_input_type = "number" if input_type == "fk-select" else input_type
    return f"""      <div>
        <label className="block text-sm font-medium text-foreground">{label}</label>
        <input type="{resolved_input_type}" name="{f.name}" defaultValue={{item?.{f.name} ?? ''}}{required}
          className="mt-1 block w-full rounded-md border-input shadow-sm text-sm" />
      </div>"""


# Columns the server sets: never form inputs or payload keys (run 29: a required "Created At" date input).
_SERVER_SET_COLUMNS = frozenset({"id", "created_at", "updated_at"})
# Stored secrets: never shown and never typed in. A person types a password; the API hashes it (run 29's Users form
# posted password_hash as plain text and the users API answered 422 "password: Field required").
_SECRET_COLUMNS = frozenset({"password_hash", "hashed_password", "password"})

_PASSWORD_FIELD_JSX = """      <div>
        <label className="block text-sm font-medium text-foreground">Password</label>
        <input type="password" name="password" autoComplete="new-password" required={!item}
          placeholder={item ? 'Leave blank to keep the current password' : ''}
          className="mt-1 block w-full rounded-md border-input shadow-sm text-sm" />
      </div>"""


def _table_of(entities, ref: str) -> str:
    """The API path segment (/api/<table>) of the entity `ref` names: its real table (SupportStaff ->
    support_staff), the old `<snake>s` guess only for a reference that is no entity of the app."""
    hit = resolve_ref(entities or [], ref)
    return hit[1] if hit and hit[1] else "".join("_" + c.lower() if c.isupper() else c for c in ref).lstrip("_") + "s"


def generate_ir_entity_page(entity: IREntity, entities=None) -> str:
    """Generate a complete EntityPage.tsx with typed form fields from IR. entities: the app's IR entities, so FK
    dropdowns query the referenced entity's real endpoint."""
    name = entity.name
    table = entity.table
    label = name.replace("_", " ")
    has_secret = any(f.name.lower() in _SECRET_COLUMNS for f in entity.fields)
    shown = [f for f in entity.fields if f.name.lower() not in _SECRET_COLUMNS]
    editable = [f for f in shown if f.name.lower() not in _SERVER_SET_COLUMNS]

    # Collect FK refs → unique query hooks.
    # If f.ref_entity is missing but field name ends in _id, infer the ref entity
    # (e.g. customer_id → Customer) so a select dropdown can still be generated.
    fk_hook_lines = []
    fk_var_map: dict[str, str] = {}
    seen_refs: set[str] = set()
    for f in entity.fields:
        if f.type != AetherType.FK:
            continue
        ref = f.ref_entity or ""
        if not ref and f.name.endswith("_id"):
            # Infer PascalCase entity name from field name: customer_id → Customer
            ref = f.name[:-3].replace("_", " ").title().replace(" ", "")
        if not ref:
            continue
        data_var = ref[0].lower() + ref[1:] + "Data"
        fk_var_map[f.name] = data_var
        if ref not in seen_refs:
            seen_refs.add(ref)
            ref_table = _table_of(entities, ref)
            fk_hook_lines.append(
                f"  const {{ data: {data_var} }} = useQuery({{ queryKey: ['{ref_table}'], "
                f"queryFn: () => api.get('/{ref_table}').then(r => r.data) }});"
            )
    fk_hooks = ("\n" + "\n".join(fk_hook_lines)) if fk_hook_lines else ""

    # Lookup maps for FK fields (reuse the ref data already fetched for dropdowns)
    fk_lookup_lines = []
    for ref in seen_refs:
        data_var = ref[0].lower() + ref[1:] + "Data"
        lookup_var = ref[0].lower() + ref[1:] + "Lookup"
        fk_lookup_lines.append(
            f"  const {lookup_var}: Record<number, string> = Object.fromEntries("
            f"({data_var}?.items ?? {data_var} ?? []).map((r: any) => "
            f"[r.id, r.name ?? r.title ?? r.label ?? r.email ?? String(r.id)]));"
        )
    fk_lookups = ("\n" + "\n".join(fk_lookup_lines)) if fk_lookup_lines else ""

    # Columns for the table (all fields) — FK fields resolved to names
    col_headers = "\n".join(
        f"              <th className='px-4 py-2 text-left text-xs font-medium text-muted-foreground uppercase'>"
        f"{f.name.replace('_', ' ').title()}</th>"
        for f in shown[:6]
    )

    _DATE_SUFFIXES = ("_date", "_at", "_time", "_on", "date", "time")
    _URL_SUFFIXES = ("_url", "_image", "_photo", "_avatar", "_cover", "_thumbnail", "_logo")

    def _col_cell(f: IRField) -> str:
        fname = f.name
        # Use the data_var already resolved in fk_var_map (covers inferred refs too)
        if f.type == AetherType.FK and fname in fk_var_map:
            data_var = fk_var_map[fname]
            lookup_var = data_var[:-4] + "Lookup"  # e.g. customerData → customerLookup
            return (
                f"              <td className='px-4 py-2 text-sm text-foreground'>"
                f"{{{lookup_var}[row.{fname} ?? 0] ?? row.{fname}}}</td>"   # nullable FK: undefined cannot index (TS2538)
            )
        if any(fname.endswith(s) or fname == s.lstrip("_") for s in _DATE_SUFFIXES):
            return (
                f"              <td className='px-4 py-2 text-sm text-muted-foreground'>"
                f"{{row.{fname} ? new Date(row.{fname}).toLocaleDateString(undefined, {{year:'numeric',month:'short',day:'numeric'}}) : '—'}}</td>"
            )
        if any(fname.endswith(s) for s in _URL_SUFFIXES):
            return (
                f"              <td className='px-4 py-2'>"
                f"{{row.{fname} ? <img src={{String(row.{fname})}} alt='' loading='lazy' className='w-10 h-10 object-cover rounded shadow-sm' onError={{(e)=>{{(e.target as HTMLImageElement).style.display='none'}}}} /> : <span className='text-muted-foreground text-xs'>—</span>}}</td>"
            )
        return f"              <td className='px-4 py-2 text-sm text-foreground'>{{String(row.{fname} ?? '')}}</td>"

    col_cells = "\n".join(_col_cell(f) for f in shown[:6])
    form_fields = "\n".join(_form_field_jsx(f, fk_var_map.get(f.name)) for f in editable)
    if has_secret:
        form_fields += "\n" + _PASSWORD_FIELD_JSX

    # FIX 13: Build typed payload extraction
    payload_fields = []
    for f in editable:
        if f.type in (AetherType.INTEGER, AetherType.FK):
            payload_fields.append(f"      {f.name}: fd.get('{f.name}') ? parseInt(fd.get('{f.name}') as string, 10) : undefined,")
        elif f.type == AetherType.DECIMAL:
            payload_fields.append(f"      {f.name}: fd.get('{f.name}') ? parseFloat(fd.get('{f.name}') as string) : undefined,")
        elif f.type == AetherType.BOOLEAN:
            payload_fields.append(f"      {f.name}: fd.get('{f.name}') === 'on',")
        else:
            payload_fields.append(f"      {f.name}: fd.get('{f.name}') as string || undefined,")
    if has_secret:   # blank on edit = keep the current password (the key is left out)
        payload_fields.append("      password: fd.get('password') as string || undefined,")
    payload_jsx = "\n".join(payload_fields)
    # The typed password is not a field of the entity type (the stored hash never reaches the client), so the
    # payload type must allow it: `password` in a Partial<Member> literal is TS2353 (nightly tsc, team_tracker spec).
    payload_type = f"Partial<{name}> & {{ password?: string }}" if has_secret else f"Partial<{name}>"

    plural_label = label + ("s" if not label.endswith("s") else "")

    return f"""import React, {{ useState }} from 'react';
import {{ useQuery, useMutation, useQueryClient }} from '@tanstack/react-query';
import {{ api, apiErrorMessage }} from '../lib/api';
import type {{ {name} }} from '../types';

export default function {name}Page() {{
  const qc = useQueryClient();
  const [editing, setEditing] = useState<{name} | null | 'new'>(null);
  const [page, setPage] = useState(1);
  // A rejected save keeps the dialog open and says why (KAN-242: a 422 used to leave it silently open).
  const [saveError, setSaveError] = useState<string | null>(null);

  const {{ data, isLoading }} = useQuery({{
    queryKey: ['{table}', page],
    queryFn: () => api.get('/{table}', {{ params: {{ page, limit: 20 }} }}).then(r => r.data),
  }});{fk_hooks}{fk_lookups}

  const save = useMutation({{
    mutationFn: (payload: {payload_type}) =>
      editing === 'new'
        ? api.post('/{table}', payload)
        : api.patch(`/{table}/${{(editing as {name}).id}}`, payload),
    onSuccess: () => {{ qc.invalidateQueries({{ queryKey: ['{table}'] }}); setEditing(null); setSaveError(null); }},
    onError: (err: unknown) => setSaveError(apiErrorMessage(err, 'Could not save {label}')),
  }});

  const remove = useMutation({{
    mutationFn: (id: number) => api.delete(`/{table}/${{id}}`),
    onSuccess: () => qc.invalidateQueries({{ queryKey: ['{table}'] }}),
    onError: (err: unknown) => window.alert(apiErrorMessage(err, 'Could not delete {label}')),
  }});

  const rows: {name}[] = data?.items ?? data ?? [];
  const total = data?.total ?? rows.length;

  function handleSubmit(e: React.FormEvent<HTMLFormElement>) {{
    e.preventDefault();
    const fd = new FormData(e.currentTarget);
    const payload: {payload_type} = {{
{payload_jsx}
    }};
    setSaveError(null);
    save.mutate(payload as any);
  }}

  return (
    <div className="p-6">
      <div className="flex items-center justify-between mb-4">
        <h1 className="text-2xl font-bold text-foreground">{plural_label}</h1>
        <button onClick={{() => setEditing('new')}}
          className="px-4 py-2 bg-primary text-primary-foreground rounded-lg text-sm font-medium hover:opacity-90"
          aria-label="Create new {label}">
          + New {label}
        </button>
      </div>

      {{isLoading ? (
        <div role="status" aria-label="Loading {plural_label}" className="space-y-3">
          {{[1,2,3,4,5].map(i => (
            <div key={{i}} className="h-12 bg-muted rounded-lg animate-pulse" />
          ))}}
          <span className="sr-only">Loading…</span>
        </div>
      ) : rows.length === 0 ? (
        <div className="text-center py-16 border-2 border-dashed border-border rounded-xl" role="status">
          <div className="text-4xl mb-3">📋</div>
          <h3 className="text-lg font-medium text-foreground">No {plural_label} yet</h3>
          <p className="text-muted-foreground">Get started by creating your first {label}.</p>
          <button onClick={{() => setEditing('new')}}
            className="mt-4 text-primary font-semibold hover:underline">
            + Add {label}
          </button>
        </div>
      ) : (
        <>
          <div className="overflow-x-auto rounded-xl border border-border">
            <table className="min-w-full divide-y divide-border" aria-label="{plural_label} list">
              <thead className="bg-muted">
                <tr>
{col_headers}
                  <th className="px-4 py-2"></th>
                </tr>
              </thead>
              <tbody className="divide-y divide-border">
                {{rows.map(row => (
                  <tr key={{row.id}} className="hover:bg-muted">
{col_cells}
                    <td className="px-4 py-2 text-sm text-right space-x-3">
                      <button onClick={{() => setEditing(row)}}
                        className="text-primary hover:text-accent-foreground font-medium"
                        aria-label="Edit {{row.id}}">Edit</button>
                      <button onClick={{() => {{ if(confirm('Delete?')) remove.mutate(row.id) }}}}
                        className="text-destructive hover:text-destructive font-medium"
                        aria-label="Delete {{row.id}}">Delete</button>
                    </td>
                  </tr>
                ))}}
              </tbody>
            </table>
          </div>

          {{/* FIX 14: Pagination controls */}}
          <div className="flex items-center justify-between mt-4" aria-label="Pagination">
            <span className="text-sm text-muted-foreground">
              Showing {{((page - 1) * 20) + 1}}–{{Math.min(page * 20, total)}} of {{total}}
            </span>
            <div className="flex gap-2">
              <button
                onClick={{() => setPage(p => Math.max(1, p - 1))}}
                disabled={{page === 1}}
                className="px-3 py-1.5 text-sm rounded-lg border border-border disabled:opacity-40 hover:bg-muted"
                aria-label="Previous page"
              >
                ← Prev
              </button>
              <span className="px-3 py-1.5 text-sm text-foreground font-medium">Page {{page}}</span>
              <button
                onClick={{() => setPage(p => p + 1)}}
                disabled={{page * 20 >= total}}
                className="px-3 py-1.5 text-sm rounded-lg border border-border disabled:opacity-40 hover:bg-muted"
                aria-label="Next page"
              >
                Next →
              </button>
            </div>
          </div>
        </>
      )}}

      {{editing && (
        <div className="fixed inset-0 bg-black/40 flex items-center justify-center z-50 p-4"
          role="dialog" aria-modal="true" aria-labelledby="modal-title">
          <div className="bg-card rounded-xl p-6 w-full max-w-lg shadow-xl max-h-[90vh] overflow-y-auto">
            <h2 id="modal-title" className="text-xl font-bold text-foreground mb-6">
              {{editing === 'new' ? 'New {label}' : 'Edit {label}'}}
            </h2>
            <form onSubmit={{handleSubmit}} className="space-y-4">
              {{/* typed form fields generated from Domain IR */}}
              {{(() => {{ const item = editing === 'new' ? null : editing; return (
                <>
{form_fields}
                </>
              ); }})()}}
              {{saveError && (
                <p role="alert" className="text-sm text-destructive bg-destructive-soft border border-destructive rounded-lg px-3 py-2">{{saveError}}</p>
              )}}
              <div className="flex justify-end gap-3 pt-6 border-t mt-6">
                <button type="button" onClick={{() => {{ setEditing(null); setSaveError(null); }}}}
                  className="px-4 py-2 text-sm font-medium text-foreground bg-muted border border-border rounded-lg hover:bg-muted">
                  Cancel
                </button>
                <button type="submit"
                  disabled={{save.isPending}}
                  className="px-6 py-2 bg-primary text-primary-foreground rounded-lg text-sm font-bold hover:opacity-90 shadow-sm disabled:opacity-50">
                  {{save.isPending ? 'Saving…' : 'Save {label}'}}
                </button>
              </div>
            </form>
          </div>
        </div>
      )}}
    </div>
  );
}}
"""
