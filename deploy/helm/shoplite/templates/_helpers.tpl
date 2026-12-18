{{/* Labels shared by every ShopLite object. `app` is what LogQL and the tools select on. */}}
{{- define "shoplite.labels" -}}
app: {{ .name }}
app.kubernetes.io/name: {{ .name }}
app.kubernetes.io/part-of: shoplite
app.kubernetes.io/instance: {{ .root.Release.Name }}
app.kubernetes.io/managed-by: {{ .root.Release.Service }}
helm.sh/chart: {{ printf "%s-%s" .root.Chart.Name .root.Chart.Version }}
{{- end }}

{{/* host:port the services use for a datastore: through Toxiproxy when it is enabled. */}}
{{- define "shoplite.postgresAddr" -}}
{{- if .Values.toxiproxy.enabled -}}toxiproxy:15432{{- else -}}postgres:5432{{- end -}}
{{- end }}

{{- define "shoplite.redisAddr" -}}
{{- if .Values.toxiproxy.enabled -}}toxiproxy:16379{{- else -}}redis:6379{{- end -}}
{{- end }}

{{- define "shoplite.paymentProviderAddr" -}}
{{- if .Values.toxiproxy.enabled -}}toxiproxy:18000{{- else -}}payment-mock:8000{{- end -}}
{{- end }}

{{/* Toxiproxy proxies; keep in step with deploy/toxiproxy/toxiproxy.json. */}}
{{- define "shoplite.toxiproxyConfig" -}}
[
  {"name": "redis", "listen": "0.0.0.0:16379", "upstream": "redis:6379", "enabled": true},
  {"name": "postgres", "listen": "0.0.0.0:15432", "upstream": "postgres:5432", "enabled": true},
  {"name": "payment_provider", "listen": "0.0.0.0:18000", "upstream": "payment-mock:8000", "enabled": true}
]
{{- end }}

{{- define "shoplite.selector" -}}
app: {{ .name }}
{{- end }}
