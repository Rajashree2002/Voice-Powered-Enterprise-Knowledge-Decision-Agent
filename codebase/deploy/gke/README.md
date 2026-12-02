# Google Cloud pilot deployment

The manifest runs the Copilot and its authenticated HTTPS sharing gateway on GKE Autopilot. It uses the Cloud SQL Auth Proxy on loopback, private Memorystore for Redis, and persistent disks for Qdrant and uploaded documents.

1. Prepare a VPC, Cloud SQL for PostgreSQL with private IP, and Memorystore for Redis on the same reachable VPC. Restore the Copilot database schema and migrations through v9 to the `enterprise_copilot` database. The deployment runs v10 at startup.
2. Create a GKE Autopilot cluster on that VPC with Cloud Logging and Monitoring enabled. The Kubernetes service account `copilot` uses Workload Identity. Bind it to the Google service account that has `roles/cloudsql.client` and configure the binding for the chosen Kubernetes namespace. Restrict Redis and Qdrant to the pilot namespace and authorized workloads.
3. Build the multi-stage Dockerfile from the codebase root, tag the image with an immutable release tag, and push it to Artifact Registry.
4. Create the `copilot-backend` Kubernetes Secret with `POSTGRES_USER`, `POSTGRES_PASSWORD`, `SECRET_KEY`, and `GEMINI_API_KEY`. Create the `copilot-sharing` Secret with `COPILOT_SHARE_USERNAME`, `COPILOT_SHARE_PASSWORD`, and `COPILOT_SHARE_SESSION_KEY`. Keep all values in the approved secret store.
5. Set `COPILOT_IMAGE`, `CLOUD_SQL_SERVICE_ACCOUNT`, `SQL_CONNECTION_NAME`, and `MEMORYSTORE_HOST` in the deployment shell and run:

   ```sh
   envsubst '${COPILOT_IMAGE} ${CLOUD_SQL_SERVICE_ACCOUNT} ${SQL_CONNECTION_NAME} ${MEMORYSTORE_HOST}' < deploy/gke/pilot.yaml | kubectl apply -f -
   kubectl rollout status statefulset/qdrant
   kubectl rollout status deployment/copilot
   ```

6. Route approved HTTPS traffic to the `copilot` Service on port 3001. Preserve the original host and enable WebSocket upgrades. The backend on loopback and the Qdrant Service are internal. In Cloud Monitoring, watch pod readiness, restart counts, memory, and Cloud SQL and Memorystore utilization. Run a Gemini Live smoke test and review the gateway and backend logs.

This is a single-replica pilot configuration. Use persistent disks and the database backup policy for recovery. Google Cloud references cover [Autopilot](https://cloud.google.com/kubernetes-engine/docs/how-to/creating-an-autopilot-cluster) and [connecting GKE to Cloud SQL](https://cloud.google.com/sql/docs/postgres/connect-kubernetes-engine).
