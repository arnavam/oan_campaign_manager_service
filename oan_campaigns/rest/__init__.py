"""REST API of OAN Campaigns, for the Campaign Manager portal.

Routes are declared with `oan_auth_service`'s router, as the other OAN Frappe services do:
every path takes a JWT (the shared sign-in) unless it is declared public, answers in the
shared envelope (`status`, `message`, `data`, `meta`) and refuses unknown request fields.
The version lives in the package (`rest.v1`); a breaking change opens `rest.v2`.
"""
