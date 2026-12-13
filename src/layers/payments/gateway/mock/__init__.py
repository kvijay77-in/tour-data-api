"""Mock payment gateway (dev and test only)."""

import os

# Second guard: the registry also refuses the mock in prod.
if os.environ.get("ENVIRONMENT") == "prod":
    raise ImportError("The mock payment gateway is not available in prod")
