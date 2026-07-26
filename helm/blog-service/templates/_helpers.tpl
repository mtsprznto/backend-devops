{{/*
Common labels applied to all resources.
*/}}
{{- define "blog-api.labels" -}}
app.kubernetes.io/name: blog-api
app.kubernetes.io/instance: {{ .Release.Name }}
app.kubernetes.io/version: {{ .Chart.AppVersion | quote }}
app.kubernetes.io/managed-by: {{ .Release.Service }}
{{- end }}

{{/*
Selector labels (used in Deployment spec.selector.matchLabels).
These must be stable across upgrades -- they cannot change.
*/}}
{{- define "blog-api.selectorLabels" -}}
app.kubernetes.io/name: blog-api
app.kubernetes.io/instance: {{ .Release.Name }}
{{- end }}
