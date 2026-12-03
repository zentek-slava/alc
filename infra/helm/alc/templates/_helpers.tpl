{{/* Common labels. */}}
{{- define "alc.labels" -}}
app.kubernetes.io/name: alc
app.kubernetes.io/part-of: alc
app.kubernetes.io/instance: {{ .Release.Name }}
app.kubernetes.io/managed-by: {{ .Release.Service }}
helm.sh/chart: {{ .Chart.Name }}-{{ .Chart.Version }}
{{- end -}}

{{/* Selector labels for one component; call with (list $ "web"). */}}
{{- define "alc.selectorLabels" -}}
app.kubernetes.io/name: alc
app.kubernetes.io/component: {{ index . 1 }}
{{- end -}}

{{- define "alc.image" -}}
{{ .Values.image.repository }}:{{ .Values.image.tag }}
{{- end -}}

{{- define "alc.natsHost" -}}
{{ .Values.nats.serviceName }}.{{ .Release.Namespace }}.svc.cluster.local
{{- end -}}

{{/* Pod annotations that roll the pods when the image or secrets change. */}}
{{- define "alc.podAnnotations" -}}
alc/image-id: {{ .Values.image.id | quote }}
alc/secrets-checksum: {{ .Values.secretsChecksum | quote }}
{{- end -}}

{{- define "alc.podSecurityContext" -}}
runAsNonRoot: true
runAsUser: {{ .Values.appUser.uid }}
runAsGroup: {{ .Values.appUser.gid }}
fsGroup: {{ .Values.appUser.gid }}
seccompProfile:
  type: RuntimeDefault
{{- end -}}

{{- define "alc.containerSecurityContext" -}}
allowPrivilegeEscalation: false
readOnlyRootFilesystem: true
privileged: false
capabilities:
  drop: ["ALL"]
{{- end -}}

{{/* The web command; the Dockerfile's CMD is the same (tests/test_infra.py).
   --forwarded-allow-ips='*' is safe here because the alc-web NetworkPolicy admits
   ingress only from traefik, so X-Forwarded-For can only come from the ingress; the
   client IP is used for sign-in throttling. --no-access-log: a request line carries
   its query string (Inbox search terms, a sign-in `next`), which may hold personal data
   (checklist A7); the app logs its own events with identifiers only. */}}
{{- define "alc.webCommand" -}}
["uvicorn", "alc.web.app:app", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers", "--forwarded-allow-ips", "*", "--no-access-log"]
{{- end -}}

{{/* Environment of one ALC container; call with (dict "root" $ "component" "web").
   Secrets come key by key from .Values.secretKeys.<component>, never as a whole. */}}
{{- define "alc.env" -}}
{{- $ := .root -}}
- name: K8S_NAMESPACE
  valueFrom:
    fieldRef:
      fieldPath: metadata.namespace
- name: POSTGRES_PASSWORD
  valueFrom:
    secretKeyRef:
      name: {{ $.Values.secretName }}
      key: POSTGRES_PASSWORD
{{- range (index $.Values.secretKeys .component) }}
- name: {{ .name }}
  valueFrom:
    secretKeyRef:
      name: {{ $.Values.secretName }}
      key: {{ .name }}
      {{- if .optional }}
      optional: true
      {{- end }}
{{- end }}
{{- with $ }}
# LangGraph and LangChain send traces (with mail text) to LangSmith when any of these is
# true in the environment; ALC never does (checklist A5, A7). langsmith reads the *_V2
# names before the others, so all four are forced (tests/test_infra.py).
- name: LANGSMITH_TRACING_V2
  value: "false"
- name: LANGCHAIN_TRACING_V2
  value: "false"
- name: LANGSMITH_TRACING
  value: "false"
- name: LANGCHAIN_TRACING
  value: "false"
- name: DATABASE_URL
  value: "postgresql+asyncpg://{{ .Values.postgres.user }}:$(POSTGRES_PASSWORD)@alc-postgres:5432/{{ .Values.postgres.database }}"
- name: NATS_URL
  value: "nats://{{ .Values.nats.serviceName }}:{{ .Values.nats.clientPort }}"
- name: POLL_INTERVAL_SECONDS
  value: {{ .Values.config.pollIntervalSeconds | quote }}
- name: POLL_LOOKBACK_DAYS
  value: {{ .Values.config.pollLookbackDays | quote }}
- name: CLASSIFY_MAX_ATTEMPTS
  value: {{ .Values.config.classifyMaxAttempts | quote }}
- name: RETENTION_DAYS
  value: {{ .Values.config.retentionDays | quote }}
- name: AGENT_MAX_ATTEMPTS
  value: {{ .Values.config.agentMaxAttempts | quote }}
- name: CONVERSATION_START_MAX_AGE_DAYS
  value: {{ .Values.config.conversationStartMaxAgeDays | quote }}
- name: DIRECTORY_REFRESH_MAX_CALLS
  value: {{ .Values.config.directoryRefreshMaxCalls | quote }}
- name: DIRECTORY_REFRESH_DELAY_SECONDS
  value: {{ .Values.config.directoryRefreshDelaySeconds | quote }}
- name: DIRECTORY_REFRESH_RETRIES
  value: {{ .Values.config.directoryRefreshRetries | quote }}
- name: DIRECTORY_REFRESH_EVERY_HOURS
  value: {{ .Values.config.directoryRefreshEveryHours | quote }}
- name: DEV_TOOLS_ENABLED
  value: {{ .Values.config.devToolsEnabled | quote }}
- name: REMINDER_AFTER_DAYS
  value: {{ .Values.config.reminderAfterDays | quote }}
- name: STALL_AFTER_DAYS
  value: {{ .Values.config.stallAfterDays | quote }}
- name: TIMER_EVERY_MINUTES
  value: {{ .Values.config.timerEveryMinutes | quote }}
- name: SALESFORCE_CASE_RECORD_TYPE_ID
  value: {{ .Values.config.salesforceCaseRecordTypeId | quote }}
- name: SALESFORCE_CASE_OWNER_ID
  value: {{ .Values.config.salesforceCaseOwnerId | quote }}
- name: SALESFORCE_ALLOW_NON_SANDBOX
  value: {{ .Values.config.salesforceAllowNonSandbox | quote }}
- name: BURST_STAND_IN_MIN_SECONDS
  value: {{ .Values.config.burstStandInMinSeconds | quote }}
- name: BURST_STAND_IN_MAX_SECONDS
  value: {{ .Values.config.burstStandInMaxSeconds | quote }}
- name: WORKER_MIN_REPLICAS
  value: {{ .Values.worker.minReplicas | quote }}
- name: WORKER_MAX_REPLICAS
  value: {{ .Values.worker.maxReplicas | quote }}
- name: LIVENESS_FILE
  value: {{ .Values.liveness.file | quote }}
- name: HOME
  value: /tmp
- name: PYTHONDONTWRITEBYTECODE
  value: "1"
- name: PYTHONUNBUFFERED
  value: "1"
{{- end }}
{{- end -}}

{{/* Exec liveness probe on the main loop's liveness file (alc.liveness). */}}
{{- define "alc.livenessProbe" -}}
livenessProbe:
  exec:
    command: ["python", "-m", "alc.liveness", {{ .Values.liveness.maxAgeSeconds | quote }}]
  initialDelaySeconds: 30
  periodSeconds: 30
  timeoutSeconds: 10
  failureThreshold: 2
{{- end -}}

{{- define "alc.tmpVolumeMount" -}}
- name: tmp
  mountPath: /tmp
{{- end -}}

{{- define "alc.tmpVolume" -}}
- name: tmp
  emptyDir:
    sizeLimit: 256Mi
{{- end -}}

{{/*
A long-running ALC Deployment; call with
(dict "root" $ "name" "poller" "command" (list ...) "replicas" 1 "recreate" true "resources" ...)
*/}}
{{- define "alc.deployment" -}}
{{- $ := .root -}}
apiVersion: apps/v1
kind: Deployment
metadata:
  name: alc-{{ .name }}
  labels:
    {{- include "alc.labels" $ | nindent 4 }}
    app.kubernetes.io/component: {{ .name }}
spec:
  {{- if hasKey . "replicas" }}
  replicas: {{ .replicas }}
  {{- end }}
  revisionHistoryLimit: 3
  {{- if .recreate }}
  strategy:
    type: Recreate
  {{- end }}
  selector:
    matchLabels:
      {{- include "alc.selectorLabels" (list $ .name) | nindent 6 }}
  template:
    metadata:
      labels:
        {{- include "alc.labels" $ | nindent 8 }}
        app.kubernetes.io/component: {{ .name }}
      annotations:
        {{- include "alc.podAnnotations" $ | nindent 8 }}
    spec:
      {{- with .terminationGracePeriodSeconds }}
      terminationGracePeriodSeconds: {{ . }}
      {{- end }}
      serviceAccountName: {{ .serviceAccount | default "alc-app" }}
      automountServiceAccountToken: {{ .automountToken | default false }}
      securityContext:
        {{- include "alc.podSecurityContext" $ | nindent 8 }}
      containers:
        - name: {{ .name }}
          image: {{ include "alc.image" $ }}
          imagePullPolicy: {{ $.Values.image.pullPolicy }}
          command:
            {{- toYaml .command | nindent 12 }}
          {{- with .ports }}
          ports:
            {{- toYaml . | nindent 12 }}
          {{- end }}
          env:
            {{- include "alc.env" (dict "root" $ "component" .name) | nindent 12 }}
          {{- with .probes }}
          {{- toYaml . | nindent 10 }}
          {{- end }}
          {{- if .liveness }}
          {{- include "alc.livenessProbe" $ | nindent 10 }}
          {{- end }}
          resources:
            {{- toYaml .resources | nindent 12 }}
          securityContext:
            {{- include "alc.containerSecurityContext" $ | nindent 12 }}
          volumeMounts:
            {{- include "alc.tmpVolumeMount" $ | nindent 12 }}
      volumes:
        {{- include "alc.tmpVolume" $ | nindent 8 }}
{{- end -}}
