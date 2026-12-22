{{- define "fdp.name" -}}
{{- default .Chart.Name .Values.nameOverride | trunc 63 | trimSuffix "-" -}}
{{- end -}}

{{- define "fdp.fullname" -}}
{{- if .Values.fullnameOverride -}}
{{- .Values.fullnameOverride | trunc 63 | trimSuffix "-" -}}
{{- else -}}
{{- $name := default .Chart.Name .Values.nameOverride -}}
{{- if contains $name .Release.Name -}}
{{- .Release.Name | trunc 63 | trimSuffix "-" -}}
{{- else -}}
{{- printf "%s-%s" .Release.Name $name | trunc 63 | trimSuffix "-" -}}
{{- end -}}
{{- end -}}
{{- end -}}

{{- define "fdp.chart" -}}
{{- printf "%s-%s" .Chart.Name .Chart.Version | replace "+" "_" | trunc 63 | trimSuffix "-" -}}
{{- end -}}

{{- define "fdp.labels" -}}
helm.sh/chart: {{ include "fdp.chart" . }}
app.kubernetes.io/name: {{ include "fdp.name" . }}
app.kubernetes.io/instance: {{ .Release.Name }}
app.kubernetes.io/part-of: forwardmeasure-data-processing
app.kubernetes.io/version: {{ .Chart.AppVersion | quote }}
app.kubernetes.io/managed-by: {{ .Release.Service }}
{{- end -}}

{{- define "fdp.componentLabels" -}}
{{ include "fdp.labels" .root }}
app.kubernetes.io/component: {{ .component }}
{{- end -}}

{{- define "fdp.selectorLabels" -}}
app.kubernetes.io/name: {{ include "fdp.name" .root }}
app.kubernetes.io/instance: {{ .root.Release.Name }}
app.kubernetes.io/component: {{ .component }}
{{- end -}}

{{- define "fdp.operatorServiceAccountName" -}}
{{- if .Values.operator.serviceAccount.create -}}
{{- default (printf "%s-operator" (include "fdp.fullname" .)) .Values.operator.serviceAccount.name -}}
{{- else -}}
{{- default "default" .Values.operator.serviceAccount.name -}}
{{- end -}}
{{- end -}}

{{- define "fdp.launcherServiceAccountName" -}}
{{- if .Values.launcher.serviceAccount.create -}}
{{- default (printf "%s-launcher" (include "fdp.fullname" .)) .Values.launcher.serviceAccount.name -}}
{{- else -}}
{{- default "default" .Values.launcher.serviceAccount.name -}}
{{- end -}}
{{- end -}}

{{- define "fdp.runnerServiceAccountName" -}}
{{- if .Values.runners.serviceAccount.create -}}
{{- default (printf "%s-runner" (include "fdp.fullname" .)) .Values.runners.serviceAccount.name -}}
{{- else -}}
{{- default "default" .Values.runners.serviceAccount.name -}}
{{- end -}}
{{- end -}}

{{- define "fdp.imageRef" -}}
{{- if .digest -}}
{{- printf "%s@%s" .repository .digest -}}
{{- else -}}
{{- printf "%s:%s" .repository .tag -}}
{{- end -}}
{{- end -}}

{{- define "fdp.operatorImage" -}}
{{- include "fdp.imageRef" (dict "repository" .Values.image.repository "tag" (default .Chart.AppVersion .Values.image.tag) "digest" .Values.image.digest) -}}
{{- end -}}

{{- define "fdp.launcherImage" -}}
{{- include "fdp.imageRef" (dict "repository" .Values.launcher.image.repository "tag" (default (default .Chart.AppVersion .Values.image.tag) .Values.launcher.image.tag) "digest" .Values.launcher.image.digest) -}}
{{- end -}}

{{- define "fdp.migrationsImage" -}}
{{- include "fdp.imageRef" (dict "repository" .Values.migrations.image.repository "tag" (default (default .Chart.AppVersion .Values.image.tag) .Values.migrations.image.tag) "digest" .Values.migrations.image.digest) -}}
{{- end -}}

{{- define "fdp.flinkRunnerImage" -}}
{{- if .Values.runners.flink.digest -}}
{{- printf "%s@%s" (regexReplaceAll ":[^:/]+$" .Values.runners.flink.image "") .Values.runners.flink.digest -}}
{{- else -}}
{{- .Values.runners.flink.image -}}
{{- end -}}
{{- end -}}

{{- define "fdp.sparkRunnerImage" -}}
{{- if .Values.runners.spark.digest -}}
{{- printf "%s@%s" (regexReplaceAll ":[^:/]+$" .Values.runners.spark.image "") .Values.runners.spark.digest -}}
{{- else -}}
{{- .Values.runners.spark.image -}}
{{- end -}}
{{- end -}}

{{- define "fdp.sparkExecutorImage" -}}
{{- $img := default .Values.runners.spark.image .Values.runners.spark.executorImage -}}
{{- $digest := default .Values.runners.spark.digest .Values.runners.spark.executorDigest -}}
{{- if $digest -}}
{{- printf "%s@%s" (regexReplaceAll ":[^:/]+$" $img "") $digest -}}
{{- else -}}
{{- $img -}}
{{- end -}}
{{- end -}}
