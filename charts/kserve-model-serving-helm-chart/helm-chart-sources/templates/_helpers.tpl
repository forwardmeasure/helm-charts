{{/*
Expand the name of the chart.
*/}}
{{- define "kserve-model-serving.name" -}}
{{- default .Chart.Name .Values.nameOverride | trunc 63 | trimSuffix "-" }}
{{- end }}

{{/*
vLLM runtime image reference resolver. The runtime requires an immutable digest.
*/}}
{{- define "kserve-model-serving.vllmImageRef" -}}
{{- $repository := .Values.vllmRuntime.image.repository -}}
{{- $digest := .Values.vllmRuntime.image.digest | default "" -}}
{{- if not (regexMatch "^sha256:[a-f0-9]{64}$" $digest) }}
{{- fail "vllmRuntime.image.digest must pin the runtime image by SHA-256" }}
{{- end }}
{{- printf "%s@%s" $repository $digest -}}
{{- end }}

{{/*
Stable cache subdirectory for a model revision.
Revision-specific paths prevent an update from mutating weights used by an
older serving revision.
*/}}
{{- define "kserve-model-serving.modelSubdir" -}}
{{- $repo := .huggingFaceRepo | replace "/" "--" -}}
{{- if .huggingFaceRevision -}}
{{- printf "%s--%s" $repo .huggingFaceRevision -}}
{{- else -}}
{{- $repo -}}
{{- end -}}
{{- end }}

{{/*
Create a default fully qualified app name.
*/}}
{{- define "kserve-model-serving.fullname" -}}
{{- if .Values.fullnameOverride }}
{{- .Values.fullnameOverride | trunc 63 | trimSuffix "-" }}
{{- else }}
{{- $name := default .Chart.Name .Values.nameOverride }}
{{- if contains $name .Release.Name }}
{{- .Release.Name | trunc 63 | trimSuffix "-" }}
{{- else }}
{{- printf "%s-%s" .Release.Name $name | trunc 63 | trimSuffix "-" }}
{{- end }}
{{- end }}
{{- end }}

{{/*
Common labels
*/}}
{{- define "kserve-model-serving.labels" -}}
helm.sh/chart: {{ printf "%s-%s" (include "kserve-model-serving.name" .) .Chart.Version | replace "+" "_" }}
app.kubernetes.io/name: {{ include "kserve-model-serving.name" . }}
app.kubernetes.io/instance: {{ .Release.Name }}
app.kubernetes.io/managed-by: {{ .Release.Service }}
{{- end }}

{{/*
ServiceAccount name resolver.
When externalModelCache is true, prefer per-model override, then
modelCache.serviceAccountName, then chart-level serviceAccount.name.
*/}}
{{- define "kserve-model-serving.serviceAccountName" -}}
{{- if and (hasKey .model "modelCache") (hasKey .model.modelCache "serviceAccountName") (.model.modelCache.serviceAccountName) -}}
{{- .model.modelCache.serviceAccountName -}}
{{- else if .Values.modelCache.serviceAccountName -}}
{{- .Values.modelCache.serviceAccountName -}}
{{- else -}}
{{- .Values.serviceAccount.name -}}
{{- end -}}
{{- end }}

{{/*
PVC name resolver.
Prefer per-model override, then chart-level modelCache.pvcName.
*/}}
{{- define "kserve-model-serving.pvcName" -}}
{{- if and (hasKey .model "modelCache") (hasKey .model.modelCache "pvcName") (.model.modelCache.pvcName) }}
{{- .model.modelCache.pvcName }}
{{- else }}
{{- .Values.modelCache.pvcName }}
{{- end }}
{{- end }}

{{/*
Skip manifest verification resolver.
Prefer per-model override, then chart-level modelCache.skipManifestVerification.
*/}}
{{- define "kserve-model-serving.skipVerification" -}}
{{- if and (hasKey .model "modelCache") (hasKey .model.modelCache "skipManifestVerification") }}
{{- .model.modelCache.skipManifestVerification | toString }}
{{- else }}
{{- .Values.modelCache.skipManifestVerification | toString }}
{{- end }}
{{- end }}

{{/*
Model download image resolver.
digest takes precedence over tag.
Prefer per-model override for registry/repository/tag/digest,
then chart-level modelDownload.image.
*/}}
{{- define "kserve-model-serving.downloadImage" -}}
{{- $img := .Values.modelDownload.image }}
{{- if and (hasKey .model "modelDownload") (hasKey .model.modelDownload "image") }}
{{- $img = .model.modelDownload.image }}
{{- end }}
{{- $registry := $img.registry | default "docker.io" }}
{{- $repo     := $img.repository }}
{{- if or (hasPrefix (printf "%s/" $registry) $repo) (regexMatch "^[^/]*[.:][^/]*/" $repo) }}
{{- $registry = "" }}
{{- end }}
{{- $reference := $repo }}
{{- if $registry }}{{ $reference = printf "%s/%s" $registry $repo }}{{ end }}
{{- $digest   := $img.digest | default "" }}
{{- if $digest }}
{{- printf "%s@%s" $reference $digest }}
{{- else }}
{{- printf "%s:%s" $reference ($img.tag | default "latest") }}
{{- end }}
{{- end }}

{{/*
Custom container image reference resolver.
digest takes precedence over tag.
Usage: include "kserve-model-serving.customImageRef" .customImage
*/}}
{{- define "kserve-model-serving.customImageRef" -}}
{{- $registry := .registry | default "docker.io" -}}
{{- $repo     := .repository -}}
{{- $digest   := .digest | default "" -}}
{{- if $digest -}}
{{- printf "%s/%s@%s" $registry $repo $digest -}}
{{- else -}}
{{- printf "%s/%s:%s" $registry $repo (.tag | default "latest") -}}
{{- end -}}
{{- end }}

{{/*
Validate chart-level settings required for external model cache mode.
*/}}
{{- define "kserve-model-serving.validateExternalModelCache" -}}
{{- if not (has .Values.modelArtifacts.source (list "download" "prepared")) }}
  {{- fail "modelArtifacts.source must be download or prepared" }}
{{- end }}
{{- if and (eq .Values.modelArtifacts.source "prepared") (not .Values.externalModelCache) }}
  {{- fail "modelArtifacts.source prepared requires externalModelCache" }}
{{- end }}
{{- if .Values.externalModelCache }}
  {{- if empty .Values.modelCache.pvcName }}
    {{- fail "modelCache.pvcName must be set when externalModelCache is true" }}
  {{- end }}
  {{- if empty .Values.modelCache.serviceAccountName }}
    {{- fail "modelCache.serviceAccountName must be set when externalModelCache is true" }}
  {{- end }}
  {{- if empty .Values.modelCache.mountPath }}
    {{- fail "modelCache.mountPath must be set when externalModelCache is true" }}
  {{- end }}
{{- end }}
{{- end }}

{{/*
Validate a model entry has required fields.
*/}}
{{- define "kserve-model-serving.validateModel" -}}
{{- if not .model.name }}
{{- fail "model entry missing required field: name" }}
{{- end }}
{{- if not .model.runtime }}
{{- fail (printf "model '%s' missing required field: runtime" .model.name) }}
{{- end }}
{{- if not .model.resources }}
{{- fail (printf "model '%s' missing required field: resources" .model.name) }}
{{- end }}
{{- if not .model.scaling }}
{{- fail (printf "model '%s' missing required field: scaling" .model.name) }}
{{- end }}

{{- if eq .Values.modelArtifacts.source "prepared" }}
  {{- if not ((.model.apiKey | default dict).secretName | default "") }}
    {{- fail (printf "model '%s' prepared serving requires apiKey.secretName" .model.name) }}
  {{- end }}
  {{- if not (contains "@sha256:" (include "kserve-model-serving.downloadImage" .)) }}
    {{- fail (printf "model '%s' requires a pinned verification image" .model.name) }}
  {{- end }}
  {{- if ne .model.runtime "vllm" }}
    {{- fail (printf "model '%s' prepared artifacts currently require runtime vllm" .model.name) }}
  {{- end }}
  {{- if or .model.artifactManifestConfigMap (not (regexMatch "^[0-9a-f]{64}$" (.model.artifactManifestSha256 | default ""))) }}
    {{- fail (printf "model '%s' requires an independently supplied artifactManifestSha256; publisher-generated receipts are not accepted" .model.name) }}
  {{- end }}
  {{- if .Values.modelCache.skipManifestVerification }}
    {{- fail (printf "model '%s' prepared artifacts cannot skip manifest verification" .model.name) }}
  {{- end }}
  {{- if .Values.huggingFace.token.secretName }}
    {{- fail (printf "model '%s' prepared serving must not receive a Hugging Face token" .model.name) }}
  {{- end }}
{{- end }}
{{- if eq .model.runtime "vllm" }}
  {{- if not (regexMatch "^[0-9]+$" ((.model.gpu | default 0) | toString)) }}
    {{- fail (printf "model '%s' gpu must be a non-negative integer" .model.name) }}
  {{- end }}
  {{- if lt (int (.model.gpu | default 0)) 0 }}
    {{- fail (printf "model '%s' gpu cannot be negative" .model.name) }}
  {{- end }}
  {{- if and (eq (int (.model.gpu | default 0)) 0) (not .model.vllmImage) }}
    {{- fail (printf "model '%s' CPU serving requires an explicitly qualified vllmImage" .model.name) }}
  {{- end }}
  {{- with .model.vllmImage }}
    {{- if or (not .repository) (not (regexMatch "^sha256:[a-f0-9]{64}$" (.digest | default ""))) }}
      {{- fail (printf "model '%s' vllmImage requires repository and immutable digest" $.model.name) }}
    {{- end }}
  {{- end }}
  {{- $apiKey := .model.apiKey | default dict }}
  {{- if and (not ($apiKey.secretName | default "")) (ne (get $apiKey "required" | toString) "false") }}
    {{- fail (printf "model '%s' requires apiKey.secretName (or explicit apiKey.required: false)" .model.name) }}
  {{- end }}
  {{- if and $apiKey.secretName (not $apiKey.secretKey) }}
    {{- fail (printf "model '%s' requires apiKey.secretKey" .model.name) }}
  {{- end }}
  {{- range .model.args }}
    {{- if regexMatch "^--(model|model_id|served-model-name|tokenizer|api-key)(=|$)" . }}
      {{- fail (printf "model '%s' cannot override chart-managed model, tokenizer, served-model-name or api-key arguments" $.model.name) }}
    {{- end }}
  {{- end }}
  {{- range $key, $val := .model.env }}
    {{- if or (eq $key "VLLM_API_KEY") (and (eq $.Values.modelArtifacts.source "prepared") (has $key (list "HF_TOKEN" "HUGGING_FACE_HUB_TOKEN" "HUGGINGFACE_HUB_TOKEN"))) }}
      {{- fail (printf "model '%s' cannot set credential environment variable %s as a literal" $.model.name $key) }}
    {{- end }}
    {{- if and (eq $.Values.modelArtifacts.source "prepared") (has $key (list "HF_HUB_OFFLINE" "TRANSFORMERS_OFFLINE")) (ne ($val | toString) "1") }}
      {{- fail (printf "model '%s' cannot disable offline loading" $.model.name) }}
    {{- end }}
  {{- end }}
{{- end }}

{{- if eq .model.runtime "kserve-custom" }}
  {{- if not .model.customImage }}
  {{- fail (printf "model '%s' with runtime kserve-custom missing required field: customImage" .model.name) }}
  {{- end }}
  {{- if not .model.customImage.repository }}
  {{- fail (printf "model '%s' customImage missing required field: repository" .model.name) }}
  {{- end }}
{{- else }}
  {{- if not .model.huggingFaceRepo }}
  {{- fail (printf "model '%s' missing required field: huggingFaceRepo" .model.name) }}
  {{- end }}
{{- end }}

{{- if or (ne .model.runtime "kserve-custom") .Values.externalModelCache }}
  {{- if not .model.huggingFaceRepo }}
  {{- fail (printf "model '%s' missing required field: huggingFaceRepo" .model.name) }}
  {{- end }}
  {{- if not .model.huggingFaceRevision }}
  {{- fail (printf "model '%s' missing required field: huggingFaceRevision" .model.name) }}
  {{- end }}
  {{- if not (regexMatch "^[0-9a-f]{40}$" (.model.huggingFaceRevision | toString)) }}
  {{- fail (printf "model '%s' huggingFaceRevision must be a full 40-character lowercase commit SHA" .model.name) }}
  {{- end }}
{{- end }}
{{- end }}
