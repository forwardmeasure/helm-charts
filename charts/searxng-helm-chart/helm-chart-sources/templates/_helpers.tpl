{{- define "searxng.selectorLabels" -}}
app.kubernetes.io/name: {{ .Chart.Name }}
app.kubernetes.io/instance: {{ .Release.Name }}
{{- if .Values.providers }}
app.kubernetes.io/component: metasearch
{{- end }}
{{- end }}

{{- define "searxng.labels" -}}
{{ include "searxng.selectorLabels" . }}
helm.sh/chart: {{ printf "%s-%s" .Chart.Name .Chart.Version | replace "+" "_" | trunc 63 | trimSuffix "-" }}
app.kubernetes.io/managed-by: {{ .Release.Service }}
app.kubernetes.io/version: {{ .Chart.AppVersion | quote }}
{{- end }}

{{- define "searxng.validate" -}}
{{- range $engine := .engines -}}
{{- if not (has $engine (list "brave" "duckduckgo" "bing news" "google news" "wikipedia")) }}
{{- fail "Unrecognised engine for this pinned version of SearXNG" }}
{{- end }}
{{- if and (eq $engine "wikipedia") (not (regexMatch "^mailto:[^[:space:]@]+@[^[:space:]@]+$" $.Values.contactUrl)) }}
{{- fail "Wikipedia requires an operator contactUrl in mailto: form" }}
{{- end }}
{{- if and $.Values.proxy.managed (not (has $engine (list "brave" "duckduckgo"))) }}
{{- fail "The managed proxy supports Brave and DuckDuckGo" }}
{{- end }}
{{- end }}
{{- $proxy := .Values.proxy -}}
{{- if eq .Values.generateSecret (not (empty .Values.existingSecret)) }}
{{- fail "Set either generateSecret or existingSecret" }}
{{- end }}
{{- $labels := dict }}
{{- if not .Values.generateSecret }}
{{- $_ := set $labels "existingSecret" .Values.existingSecret }}
{{- end }}
{{- if $proxy.managed }}
{{- if or $proxy.namespace $proxy.service $proxy.podName }}
{{- fail "A managed proxy cannot also specify an external proxy" }}
{{- end }}
{{- if lt (int $proxy.port) 1024 }}
{{- fail "Choose an unprivileged port for the managed proxy" }}
{{- end }}
{{- else }}
{{- $_ := set $labels "proxy.namespace" $proxy.namespace }}
{{- $_ := set $labels "proxy.service" $proxy.service }}
{{- $_ := set $labels "proxy.podName" $proxy.podName }}
{{- end }}
{{- range $key, $value := $labels }}
{{- if or (not (kindIs "string" $value)) (not (regexMatch "^[a-z0-9]([-a-z0-9]*[a-z0-9])?$" $value)) (gt (len $value) 63) }}
{{- fail (printf "%s must be a Kubernetes DNS label" $key) }}
{{- end }}
{{- end }}
{{- if or (lt (int $proxy.port) 1) (gt (int $proxy.port) 65535) }}{{ fail "Invalid proxy port" }}{{ end }}
{{- end }}

{{- define "searxng.proxyName" -}}
{{- printf "%s-proxy" .name -}}
{{- end }}

{{- define "searxng.proxyHost" -}}
{{- if .Values.proxy.managed -}}
{{- include "searxng.proxyName" . -}}
{{- else -}}
{{- printf "%s.%s.svc" .Values.proxy.service .Values.proxy.namespace -}}
{{- end -}}
{{- end }}

{{- define "searxng.proxySelector" -}}
app.kubernetes.io/name: searxng-proxy
app.kubernetes.io/instance: {{ .Release.Name }}
{{- if .Values.providers }}
app.kubernetes.io/component: metasearch
{{- end }}
{{- end }}

{{- define "searxng.proxyLabels" -}}
{{ include "searxng.proxySelector" . }}
app.kubernetes.io/managed-by: {{ .Release.Service }}
helm.sh/chart: {{ .Chart.Name }}-{{ .Chart.Version }}
{{- end }}

{{- define "searxng.dns" -}}
- to:
    - namespaceSelector:
        matchLabels:
          kubernetes.io/metadata.name: kube-system
      podSelector:
        matchLabels:
          k8s-app: kube-dns
    {{- range .Values.dnsIPv4 }}
    - ipBlock:
        cidr: {{ printf "%s/32" . | quote }}
    {{- end }}
  ports:
    - {protocol: UDP, port: 53}
    - {protocol: TCP, port: 53}
{{- end }}
