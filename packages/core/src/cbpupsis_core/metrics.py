"""CloudWatch metrics written as log lines (the embedded metric format).

In Lambda, a JSON log line carrying an ``_aws`` block becomes CloudWatch metric
data points with no API call and no extra permission: CloudWatch Logs extracts
them as the line arrives. The request log line and the worker's health check
use it, so every number the Superadmin health page shows (US-ADM-003) is
computed from the app's own logs.

Locally (``LOG_JSON`` off) the same fields are simply part of the log record.
"""

from __future__ import annotations

import time

from cbpupsis_core.config import settings

#: One data point per HTTP request.
REQUEST_COUNT_METRIC = "RequestCount"
#: 1 for a 5xx response, else 0; summed over RequestCount it is the 5xx rate.
REQUEST_5XX_METRIC = "Request5xx"
#: Milliseconds from the request reaching the app to its response.
REQUEST_LATENCY_METRIC = "RequestLatency"
#: 1 when a scheduled health check reached the database, 0 when it failed.
HEALTH_CHECK_METRIC = "HealthCheck"

#: The dimension every metric carries, so staging and production never mix.
ENVIRONMENT_DIMENSION = "Environment"


def embedded_metrics(values: dict[str, tuple[float, str]]) -> dict[str, object]:
    """Return log ``extra`` fields that publish ``values`` as CloudWatch metrics.

    ``values`` maps a metric name to ``(value, unit)``. The namespace is
    ``settings.monitoring_namespace`` and the one dimension is the environment.
    """
    return {
        "_aws": {
            "Timestamp": int(time.time() * 1000),
            "CloudWatchMetrics": [
                {
                    "Namespace": settings.monitoring_namespace,
                    "Dimensions": [[ENVIRONMENT_DIMENSION]],
                    "Metrics": [
                        {"Name": name, "Unit": unit}
                        for name, (_value, unit) in values.items()
                    ],
                }
            ],
        },
        ENVIRONMENT_DIMENSION: settings.environment,
        **{name: value for name, (value, _unit) in values.items()},
    }
