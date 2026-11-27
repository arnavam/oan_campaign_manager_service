"""Adds the OAN Campaigns routes to Frappe's URL map and claims them with the JWT middleware.

Wired as a `before_request` hook. Importing the route modules is what declares the routes;
`oan_auth_service.api.router.make_route_registrar` then adds them once per worker and
registers each path's scheme (JWT, public) with the middleware.
"""

from oan_auth_service.api.router import NAMESPACE, make_route_registrar

MODULES = [
	"oan_campaigns.rest.v1.campaigns",
	"oan_campaigns.rest.v1.overview",
	"oan_campaigns.rest.v1.templates",
	"oan_campaigns.rest.v1.reference",
	"oan_campaigns.rest.v1.usage",
	"oan_campaigns.rest.v1.settings",
]

ensure_routes_registered = make_route_registrar(MODULES, NAMESPACE)
