{{- /*
  The CronJob of a Python job that runs scripts/<script>.py from the shared
  firefly-importer-scripts ConfigMap. Call with a dict:

    root                   the chart root context ($)
    job                    job name in kebab case; the CronJob is firefly-importer-<job>,
                           and the script is <job> with "_" for "-", plus ".py"
    values                 the job's values block; schedule and image come from it
    activeDeadlineSeconds  the job's deadline
    serviceAccountName     optional
    envFrom                optional YAML list items, after the shared config and secret
    env                    optional YAML list items
    volumeMounts           optional YAML list items, after the script mount
    volumes                optional YAML list items, after the script volume

  The YAML arguments are written at column 0; this template indents them.

  The pod label is app: firefly-importer-<job>, never app: firefly-importer: that is
  the web pod's Service selector, so a job pod carrying it would receive the web UI's
  traffic while it runs. Firefly's NetworkPolicy admits API clients by this same
  label, so a new job must be added there too.

  The script finds firefly_common.py because Python puts the script's own directory
  first on the path, and both sit in /script.
*/ -}}
{{- define "firefly-importer.python-cronjob" -}}
{{- $name := printf "firefly-importer-%s" .job }}
apiVersion: batch/v1
kind: CronJob
metadata:
  name: {{ $name }}
  namespace: {{ .root.Release.Namespace }}
  labels:
    app: {{ $name }}
    component: {{ .job }}
spec:
  schedule: {{ .values.schedule | quote }}
  concurrencyPolicy: Forbid
  successfulJobsHistoryLimit: 7
  failedJobsHistoryLimit: 3
  jobTemplate:
    spec:
      backoffLimit: 1
      activeDeadlineSeconds: {{ required (printf "%s: activeDeadlineSeconds is required" $name) .activeDeadlineSeconds }}
      template:
        metadata:
          labels:
            app: {{ $name }}
            component: {{ .job }}
        spec:
          restartPolicy: OnFailure
          {{- with .serviceAccountName }}
          serviceAccountName: {{ . }}
          {{- end }}
          containers:
            - name: {{ .job }}
              image: {{ .values.image | quote }}
              envFrom:
                - configMapRef:
                    name: firefly-importer-config
                - secretRef:
                    name: firefly-importer-secret
                {{- with .envFrom }}
                {{- . | trim | nindent 16 }}
                {{- end }}
              {{- with .env }}
              env:
                {{- . | trim | nindent 16 }}
              {{- end }}
              command: ["python3", "/script/{{ .job | replace "-" "_" }}.py"]
              volumeMounts:
                - name: script
                  mountPath: /script
                {{- with .volumeMounts }}
                {{- . | trim | nindent 16 }}
                {{- end }}
          volumes:
            - name: script
              configMap:
                name: firefly-importer-scripts
            {{- with .volumes }}
            {{- . | trim | nindent 12 }}
            {{- end }}
{{- end }}
