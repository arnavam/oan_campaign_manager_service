"""Version 1 of the OAN Campaigns API (base path `/api/v1`).

Frozen once released: additive changes only. A breaking change opens `rest/v2/`.

Endpoints, by Campaign Manager screen
-------------------------------------
    campaigns     Home list, editor, approval and reject, life cycle, wave order,
                  statistics, QR code (/api/v1/campaigns...)
    templates     Templates and New template (/api/v1/campaign-templates...)
    reference     areas picker and sync, sponsors (clients), message count and preview,
                  notifications, health (/api/v1/campaign-areas, /api/v1/campaign-sponsors,
                  /api/v1/campaign-messages, /api/v1/campaign-notifications)
    usage         Usage (/api/v1/campaign-usage)
    settings      Settings (/api/v1/campaign-settings)
"""

VERSION = "v1"
