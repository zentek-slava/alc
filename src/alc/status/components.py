"""Component keys used in the component_status table and on the Architecture page."""

WEB = "web"
POLLER = "poller"
WORKER = "worker"
SCHEDULER = "scheduler"
POSTGRES = "postgres"
NATS = "nats"
GRAPH = "graph"
OPENAI = "openai"
SNOWFLAKE = "snowflake"
SENDGRID = "sendgrid"
SALESFORCE = "salesforce"
MYNATURE = "mynature"
ZENTEK_CONNECT = "zentek_connect"
KUBERNETES = "kubernetes"

SINGLETON = "-"

INTERNAL_SERVICES = (WEB, POLLER, WORKER, SCHEDULER)

DEPLOYMENTS = {
    WEB: "alc-web",
    POLLER: "alc-poller",
    WORKER: "alc-worker",
    SCHEDULER: "alc-scheduler",
}

STATES = ("online", "degraded", "offline", "unknown")
