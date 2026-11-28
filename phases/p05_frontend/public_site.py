"""P05: the router and the public surfaces of a shaped app (KAN-263, KAN-265).

Every generated page used to sit behind `if (!getToken()) redirect('/login')`, LandingPage.tsx was never routed (and
linked a /signup route that did not exist) and the flag that asked for it was misspelled upstream. The app shape
(core/codegen/app_shape.py) now decides the router:

  marketing_site / content_site_with_admin
      /                 LandingPage        public
      /<table>          Public<Name>Page   public, for entities whose read is public
      /<table>/new      <Name>FormPage     public, for entities whose create is public
      /login, /admin/*  the admin area     login + role admin (only when the site has entities)
  saas_app / internal_tool with a landing page
      /  LandingPage (public), the app moves to /dashboard behind the login
  agent_app
      the login-gated app + /chat (ChatPage over POST /api/agent/run)
"""
from __future__ import annotations

import json
from typing import Any, Dict, List

from aether_os.core.codegen.app_shape import (
    AGENT_APP, PUBLIC_SHAPES, action_access, has_landing_page, PUBLIC, LANDING_PAGE_KEY, resolve_shape,
)
from aether_os.phases.p05_frontend.public_pages import (
    CHAT_PAGE_TSX, component, generate_form_page, generate_public_list_page, slug,
)
from aether_os.phases.p05_frontend.scaffold import to_label


def shape_context(data: Dict[str, Any], entities: List[Dict[str, Any]], domain_ir: Any = None) -> Dict[str, Any]:
    """What the frontend generators need to know about the shape, in one dict."""
    shape, policy = resolve_shape(data, domain_ir)
    ents = [e for e in entities if e.get("table") != "users" and e.get("name") != "User"]
    reads = [e for e in ents if action_access(policy, component(e), "read") == PUBLIC]
    forms = [e for e in ents if action_access(policy, component(e), "create") == PUBLIC]
    return {"shape": shape, "policy": policy, "public": shape in PUBLIC_SHAPES, "reads": reads, "forms": forms,
            "has_admin": shape not in PUBLIC_SHAPES or bool(entities),
            "landing": has_landing_page(shape, data.get(LANDING_PAGE_KEY))}


def _public_links(ctx: Dict[str, Any]) -> List[tuple]:
    links = [(f"/{slug(e)}", to_label(e["table"])) for e in ctx["reads"]]
    links += [(f"/{slug(e)}/new", to_label(component(e))) for e in ctx["forms"]]
    return links


def generate_public_app(ctx: Dict[str, Any], entities: List[Dict[str, Any]]) -> str:
    """App.tsx for a public site: the public tree first, the admin tree (if any) last.

    The admin tree is last on purpose: domain_pages._patch_app_tsx appends extra admin routes before the final "]),"."""
    imports = ["import { createRootRoute, createRoute, createRouter, Outlet, redirect } from '@tanstack/react-router'"
               if ctx["has_admin"] else "import { createRootRoute, createRoute, createRouter, Outlet } from '@tanstack/react-router'",
               "import { PublicLayout } from './components/PublicLayout'",
               "import LandingPage from './pages/LandingPage'",
               "import NotFoundPage from './pages/NotFoundPage'"]
    defs = ["const publicLayoutRoute = createRoute({ getParentRoute: () => rootRoute, id: 'public', component: PublicLayout })",
            "const landingRoute = createRoute({ getParentRoute: () => publicLayoutRoute, path: '/', component: LandingPage })"]
    public_children = ["landingRoute"]
    for e in ctx["reads"]:
        name, var = f"Public{component(e)}Page", f"public{component(e)}Route"
        imports.append(f"import {name} from './pages/{name}'")
        defs.append(f"const {var} = createRoute({{ getParentRoute: () => publicLayoutRoute, path: '/{slug(e)}', component: {name} }})")
        public_children.append(var)
    for e in ctx["forms"]:
        name, var = f"{component(e)}FormPage", f"form{component(e)}Route"
        imports.append(f"import {name} from './pages/{name}'")
        defs.append(f"const {var} = createRoute({{ getParentRoute: () => publicLayoutRoute, path: '/{slug(e)}/new', component: {name} }})")
        public_children.append(var)
    tree = ["  publicLayoutRoute.addChildren([" + ", ".join(public_children) + "]),"]
    role_fn = ""
    if ctx["has_admin"]:
        imports += ["import { AdminLayout } from './components/AdminLayout'", "import { LoginPage } from './pages/LoginPage'",
                    "import { getToken } from './lib/auth'", "import AdminDashboard from './pages/Dashboard'"]
        role_fn = ("function _getRole(): string | null {\n  try {\n    const t = getToken()\n    if (!t) return null\n"
                   "    return JSON.parse(atob(t.split('.')[1]))?.role ?? 'user'\n  } catch { return null }\n}\n")
        defs += ["const loginRoute = createRoute({ getParentRoute: () => rootRoute, path: '/login', component: LoginPage })",
                 "// The admin area: the site owner manages content and reads submissions here.\n"
                 "const adminLayoutRoute = createRoute({\n  getParentRoute: () => rootRoute,\n  id: 'admin',\n"
                 "  component: AdminLayout,\n  beforeLoad: () => {\n    const role = _getRole()\n"
                 "    if (!role) throw redirect({ to: '/login' })\n    if (role !== 'admin') throw redirect({ to: '/' })\n  },\n})",
                 "const adminDashboardRoute = createRoute({ getParentRoute: () => adminLayoutRoute, path: '/admin', component: AdminDashboard })"]
        admin_children = ["    adminDashboardRoute,"]
        for e in entities:
            page, var = f"{component(e)}Page", f"admin{component(e)}Route"
            imports.append(f"import {page} from './pages/{page}'")
            defs.append(f"const {var} = createRoute({{ getParentRoute: () => adminLayoutRoute, path: '/admin/{slug(e)}', component: {page} }})")
            admin_children.append(f"    {var},")
        tree += ["  loginRoute,", "  adminLayoutRoute.addChildren([", *admin_children, "  ]),"]
    return (f"// Auto-generated by AetherOS p05_frontend — app shape {ctx['shape']}: public pages need no login\n"
            + "\n".join(imports) + "\n\n" + role_fn
            + "\nconst rootRoute = createRootRoute({ component: () => <Outlet /> })\n\n" + "\n\n".join(defs)
            + "\n\nconst routeTree = rootRoute.addChildren([\n" + "\n".join(tree) + "\n])\n\n"
            "export const router = createRouter({ routeTree, basepath: import.meta.env.BASE_URL.replace(/\\/+$/, '') || '/', "
            "defaultNotFoundComponent: NotFoundPage })\n\n"
            "declare module '@tanstack/react-router' {\n  interface Register { router: typeof router }\n}\n")


def generate_public_layout(ctx: Dict[str, Any], project_name: str) -> str:
    links = _public_links(ctx)
    nav = "".join(f"\n          <Link to='{to}' className='text-sm font-medium text-gray-600 hover:text-gray-900'>{{{json.dumps(label)}}}</Link>"
                  for to, label in links)
    admin = ("\n          <Link to='/login' className='text-sm text-gray-400 hover:text-gray-700'>Admin</Link>"
             if ctx["has_admin"] else "")
    name = json.dumps(project_name)
    return f"""\
// Auto-generated by AetherOS p05_frontend — the public site's frame (no login)
import {{ Link, Outlet }} from '@tanstack/react-router'

export function PublicLayout() {{
  return (
    <div className="min-h-screen flex flex-col bg-white">
      <header className="sticky top-0 z-40 border-b border-gray-100 bg-white/90 backdrop-blur">
        <div className="max-w-6xl mx-auto px-4 py-4 flex flex-wrap items-center justify-between gap-4">
          <Link to='/' className="text-xl font-extrabold tracking-tight text-gray-900">{{{name}}}</Link>
          <nav className="flex flex-wrap items-center gap-5">{nav}{admin}
          </nav>
        </div>
      </header>
      <main className="flex-1"><Outlet /></main>
      <footer className="border-t border-gray-100 py-8 text-center text-sm text-gray-500">
        © {{new Date().getFullYear()}} {{{name}}}
      </footer>
    </div>
  )
}}
"""


def generate_landing_page(ctx: Dict[str, Any], project_name: str, tagline: str, features: List[str]) -> str:
    """The page at '/'. Its links point only at routes the router registers (a typed <Link> to anything else
    does not compile): the public pages, or for a login-gated app the sign-in and the dashboard."""
    if ctx["public"]:
        links = _public_links(ctx)
    else:
        links = [("/login", "Sign in"), ("/dashboard", "Open the app")]
    cta = "".join(
        f"\n            <Link to='{to}' className='rounded-xl {'bg-white text-brand-800' if i == 0 else 'border border-white/40 text-white'} "
        f"px-6 py-3 font-semibold'>{{{json.dumps(label)}}}</Link>" for i, (to, label) in enumerate(links[:3]))
    items = [str(f) for f in features if str(f).strip()][:6]
    feature_jsx = "".join(
        f"\n          <div className='rounded-2xl border border-gray-100 bg-white p-6 shadow-sm'><p className='text-gray-800'>"
        f"{{{json.dumps(f[:160])}}}</p></div>" for f in items)
    features_block = (f"""
      <section className="max-w-6xl mx-auto px-4 py-16">
        <div className="grid gap-6 md:grid-cols-3">{feature_jsx}
        </div>
      </section>""" if items else "")
    return f"""\
// Auto-generated by AetherOS p05_frontend — landing page at '/' (public, no login)
import {{ Link }} from '@tanstack/react-router'

export default function LandingPage() {{
  return (
    <div>
      <section className="bg-gradient-to-br from-brand-900 via-brand-800 to-brand-600 px-4 py-24 text-center text-white">
        <h1 className="text-4xl md:text-6xl font-extrabold tracking-tight">{{{json.dumps(project_name)}}}</h1>
        <p className="mx-auto mt-6 max-w-2xl text-lg text-white/80">{{{json.dumps(tagline)}}}</p>
        <div className="mt-10 flex flex-wrap justify-center gap-4">{cta}
        </div>
      </section>{features_block}
    </div>
  )
}}
"""


def write_shaped_surfaces(src_dir, ctx: Dict[str, Any], entities: List[Dict[str, Any]], project_name: str,
                          tagline: str, features: List[str], write) -> List[str]:
    """Write the shape's public pages (and the chat page); return the template surfaces written."""
    pages = src_dir / "pages"
    written: List[str] = []
    if ctx["landing"]:
        write(pages / "LandingPage.tsx", generate_landing_page(ctx, project_name, tagline, features))
        written.append("pages/LandingPage.tsx")
    if ctx["public"]:
        write(src_dir / "components" / "PublicLayout.tsx", generate_public_layout(ctx, project_name))
        written.append("components/PublicLayout.tsx")
        for e in ctx["reads"]:
            write(pages / f"Public{component(e)}Page.tsx", generate_public_list_page(e))
            written.append(f"pages/Public{component(e)}Page.tsx")
        for e in ctx["forms"]:
            write(pages / f"{component(e)}FormPage.tsx", generate_form_page(e))
            written.append(f"pages/{component(e)}FormPage.tsx")
    if ctx["shape"] == AGENT_APP:
        write(pages / "ChatPage.tsx", CHAT_PAGE_TSX)
        written.append("pages/ChatPage.tsx")
    return written
