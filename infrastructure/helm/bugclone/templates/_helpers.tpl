{{/* Chart name, truncated to the DNS label limit. */}}
{{- define "bugclone.name" -}}
{{- default .Chart.Name .Values.nameOverride | trunc 63 | trimSuffix "-" -}}
{{- end -}}

{{/* Fully qualified release name. */}}
{{- define "bugclone.fullname" -}}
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

{{/* Common labels. */}}
{{- define "bugclone.labels" -}}
helm.sh/chart: {{ printf "%s-%s" .Chart.Name .Chart.Version | replace "+" "_" }}
app.kubernetes.io/name: {{ include "bugclone.name" . }}
app.kubernetes.io/instance: {{ .Release.Name }}
app.kubernetes.io/version: {{ .Chart.AppVersion | quote }}
app.kubernetes.io/managed-by: {{ .Release.Service }}
app.kubernetes.io/part-of: bugclone
{{- end -}}

{{/* Selector labels for a component: include "bugclone.selectorLabels" (dict "ctx" . "component" "api") */}}
{{- define "bugclone.selectorLabels" -}}
app.kubernetes.io/name: {{ include "bugclone.name" .ctx }}
app.kubernetes.io/instance: {{ .ctx.Release.Name }}
app.kubernetes.io/component: {{ .component }}
{{- end -}}

{{/* Image reference: include "bugclone.image" (dict "ctx" . "repository" .Values.api.image.repository) */}}
{{- define "bugclone.image" -}}
{{- printf "%s%s:%s" .ctx.Values.global.imageRegistry .repository .ctx.Values.image.tag -}}
{{- end -}}

{{- define "bugclone.serviceAccountName" -}}
{{- if .Values.serviceAccount.create -}}
{{- default (include "bugclone.fullname" .) .Values.serviceAccount.name -}}
{{- else -}}
{{- default "default" .Values.serviceAccount.name -}}
{{- end -}}
{{- end -}}

{{/* Kubernetes sandbox mode of the worker (worker.runner.mode=kubernetes). */}}
{{- define "bugclone.kubernetesMode" -}}
{{- if and .Values.worker.enabled (eq .Values.worker.runner.mode "kubernetes") -}}true{{- end -}}
{{- end -}}

{{/* Dedicated service account of the worker in Kubernetes mode (no other pod gets API access). */}}
{{- define "bugclone.workerServiceAccountName" -}}
{{- printf "%s-worker" (include "bugclone.fullname" .) | trunc 63 | trimSuffix "-" -}}
{{- end -}}

{{/* Cluster-scoped names carry the namespace so that two releases never collide. */}}
{{- define "bugclone.clusterName" -}}
{{- printf "%s-%s-%s" .ctx.Release.Namespace (include "bugclone.fullname" .ctx) .suffix | trunc 63 | trimSuffix "-" -}}
{{- end -}}

{{/* Owner label value of the worker's sandbox namespaces (stable across worker pod restarts). */}}
{{- define "bugclone.sandboxExecutorId" -}}
{{- include "bugclone.workerServiceAccountName" . -}}
{{- end -}}

{{/* Name of the Secret holding BUGCLONE_DATABASE_URL and other secret settings. */}}
{{- define "bugclone.secretName" -}}
{{- if .Values.secrets.existingSecret -}}
{{- .Values.secrets.existingSecret -}}
{{- else -}}
{{- printf "%s-secrets" (include "bugclone.fullname" .) -}}
{{- end -}}
{{- end -}}

{{- define "bugclone.postgresqlSecretName" -}}
{{- if .Values.postgresql.existingSecret -}}
{{- .Values.postgresql.existingSecret -}}
{{- else -}}
{{- printf "%s-postgresql" (include "bugclone.fullname" .) -}}
{{- end -}}
{{- end -}}

{{- define "bugclone.artifactsClaimName" -}}
{{- if .Values.artifacts.persistence.existingClaim -}}
{{- .Values.artifacts.persistence.existingClaim -}}
{{- else -}}
{{- printf "%s-home" (include "bugclone.fullname" .) -}}
{{- end -}}
{{- end -}}

{{/* Pod-level security context (restricted Pod Security Standard). */}}
{{- define "bugclone.podSecurityContext" -}}
{{- toYaml .Values.podSecurityContext }}
{{- end -}}

{{/* Container-level security context (restricted Pod Security Standard). */}}
{{- define "bugclone.containerSecurityContext" -}}
{{- toYaml .Values.containerSecurityContext }}
{{- end -}}

{{/* Environment shared by API, worker, migrations and MCP. */}}
{{- define "bugclone.env" -}}
- name: BUGCLONE_HOME
  value: /var/lib/bugclone
- name: BUGCLONE_DATABASE_URL
  valueFrom:
    secretKeyRef:
      name: {{ include "bugclone.secretName" . }}
      key: BUGCLONE_DATABASE_URL
{{- if eq .Values.artifacts.backend "s3" }}
- name: BUGCLONE_S3_ACCESS_KEY_ID
  valueFrom:
    secretKeyRef:
      name: {{ include "bugclone.secretName" . }}
      key: BUGCLONE_S3_ACCESS_KEY_ID
- name: BUGCLONE_S3_SECRET_ACCESS_KEY
  valueFrom:
    secretKeyRef:
      name: {{ include "bugclone.secretName" . }}
      key: BUGCLONE_S3_SECRET_ACCESS_KEY
{{- end }}
{{- end -}}

{{/* Generated PostgreSQL password, computed once per render and shared by all templates. */}}
{{- define "bugclone.generatedPostgresPassword" -}}
{{- if not (index .Values.postgresql "generatedPassword") -}}
{{- $_ := set .Values.postgresql "generatedPassword" (randAlphaNum 32) -}}
{{- end -}}
{{- index .Values.postgresql "generatedPassword" -}}
{{- end -}}

{{/* Volumes and mounts every BugClone Python container needs with a read-only root filesystem. */}}
{{- define "bugclone.homeVolume" -}}
- name: home
{{- if and (eq .Values.artifacts.backend "fs") .Values.artifacts.persistence.enabled }}
  persistentVolumeClaim:
    claimName: {{ include "bugclone.artifactsClaimName" . }}
{{- else }}
  emptyDir: {}
{{- end }}
- name: tmp
  emptyDir:
    sizeLimit: 1Gi
{{- end -}}

{{- define "bugclone.homeMounts" -}}
- name: home
  mountPath: /var/lib/bugclone
- name: tmp
  mountPath: /tmp
{{- end -}}
