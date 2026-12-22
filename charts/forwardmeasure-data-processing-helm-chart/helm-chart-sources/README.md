# forwardmeasure-data-processing Helm Chart

Namespace-scoped Kubernetes deployment for `forwardmeasure-data-processing` (`DataPipeline` CRD, operator, framework-neutral launcher REST API, optional Liquibase migration hook, and Flink / custom Spark runner configuration).

## Publishing

Published through the repository release script:

```bash
cd /home/pn/Documents/code/forwardmeasure/helm-charts
./publish_charts.sh --chart-name forwardmeasure-data-processing-helm-chart --dry-run
```

## Custom Images (Flink & Spark)

When ready to build and publish custom FDP operator, launcher, Flink 2.2, or Spark 4.2 runner images alongside this chart, add `charts/forwardmeasure-data-processing-helm-chart/images/images.yaml` following `build_chart_images.sh`. `publish_charts.sh` builds and pushes declared images before packaging the chart.

Enable custom Spark on Kubernetes execution via:

```yaml
runners:
  spark:
    enabled: true
    image: docker.io/forwardmeasure/fdp-spark-runner:<tag>
    executorImage: docker.io/forwardmeasure/fdp-spark-runner:<tag>
    s3:
      enabled: true
      endpoint: http://minio.minio.svc:9000
      existingSecret: s3-credentials
```

## Cloud-Neutral Design

The chart embeds **zero cloud-specific sidecars or assumptions** (works identically with in-cluster PostgreSQL, AWS RDS, Azure Database for PostgreSQL Flexible Server, or GCP Cloud SQL). Cloud overlays in `forwardmeasure-data-processing/deploy/helmfile/` supply:

- **Immutable digests:** `digest` fields render `repository@sha256:...` (falling back to `:tag` when empty).
- **Identity & rollout hooks:** `podLabels` (e.g. `azure.workload.identity/use: "true"`), `podAnnotations` (e.g. `platform.credentialFingerprints`), and `serviceAccount.annotations`.
- **Optional DB proxies or CA bundles:** `extraSidecars` (Deployments), `extraInitContainers` (native sidecar for the migration Job), `extraVolumes`, and `extraVolumeMounts`.

## Security Posture

- Namespace-scoped least-privilege `Role`/`RoleBinding` for operator, launcher, and optional Spark driver pods (only read-only CRD discovery uses a `ClusterRole`).
- `runAsNonRoot: true`, `seccompProfile: RuntimeDefault`, `allowPrivilegeEscalation: false`, `capabilities.drop: ["ALL"]`, `readOnlyRootFilesystem: true`.
- Credentials (AuthZEN client secret, database credentials, Spark S3A credentials) are referenced via `existingSecret` — never embedded in chart values.
