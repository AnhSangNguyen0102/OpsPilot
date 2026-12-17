{{/* Labels shared by every ShopLite object. `app` is what LogQL and the tools select on. */}}
{{- define "shoplite.labels" -}}
app: {{ .name }}
app.kubernetes.io/name: {{ .name }}
app.kubernetes.io/part-of: shoplite
app.kubernetes.io/instance: {{ .root.Release.Name }}
app.kubernetes.io/managed-by: {{ .root.Release.Service }}
helm.sh/chart: {{ printf "%s-%s" .root.Chart.Name .root.Chart.Version }}
{{- end }}

{{- define "shoplite.selector" -}}
app: {{ .name }}
{{- end }}
