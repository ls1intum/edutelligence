# EduTelligence archive

Development continues in the original service repositories. Use the repository for the service you run to report an issue, contribute a change or choose a version for Artemis.

| Service | Repository and Artemis compatibility | Documentation |
| --- | --- | --- |
| Iris, the AI tutor | [Pyris](https://github.com/ls1intum/Pyris#artemis-compatibility) | [Pyris installation](https://ls1intum.github.io/Pyris/docs/admin/deployment/) |
| Automated assessment and feedback | [Athena](https://github.com/ls1intum/Athena#artemis-compatibility) | [Athena installation](https://ls1intum.github.io/Athena/docs/dev/setup/install/) |

This repository preserves the [combined releases](https://github.com/ls1intum/edutelligence/releases), source history, pull requests and discussions.

## Existing deployments

The repository split does not require an immediate upgrade. Keep your current images and configuration until you have tested the replacement.

For **Pyris**, follow the [legacy installation guide](https://ls1intum.github.io/Pyris/docs/admin/deployment/#legacy-pyris-installations) before changing Compose files or upgrading Weaviate.

### Athena with Docker Compose

**Before pulling images**, back up the database and configuration. Keep the old checkout and record the PostgreSQL volume name. Export `COMPOSE_PROJECT_NAME` with the existing project name. In the old `athena/` directory, save a rollback override for every service, including PostgreSQL and Caddy. Take the image ID from the running container because the registry tag may already have moved.

```bash
(
  set -euC
  services=$(docker compose -f docker-compose.prod.yml config --services)
  printf 'services:\n' > rollback.yml
  for service in $services; do
    container=$(docker compose -f docker-compose.prod.yml ps -q "$service")
    test -n "$container"
    id=$(docker container inspect --format '{{.Image}}' "$container")
    image="athena-rollback/$service:${id#sha256:}"
    docker image tag "$id" "$image"
    printf '  %s:\n    image: %s\n' "$service" "$image" >> rollback.yml
  done
)
```

Stop if the command fails. Use only a complete override from a successful run. Keep these local images and the override until you have verified the migration. Do not prune them.

**Prepare the replacement** at the root of the [Athena checkout](https://github.com/ls1intum/Athena). Restore `deployments.ini` and `modules.ini` and keep the same environment files, domain and TLS paths. Set `ATHENA_TAG` explicitly. The default changed from `develop` to `v3.9`. See the [Docker setup](https://ls1intum.github.io/Athena/docs/dev/run/docker/#published-images).

Create the [digest override](https://docs.docker.com/reference/cli/docker/compose/config/) once. Test it on an isolated installation with a copy of the database and verify feedback in Artemis. Use the same file for the switch.

```bash
docker compose -f docker-compose.prod.yml config --lock-image-digests -o release.yml
docker compose -f docker-compose.prod.yml -f release.yml config --images
```

Check that every image includes `@sha256:` and matches the digest tested for that service. In a private terminal, run the second command without `--images` to verify the mounts and original `postgres_data` volume. The output may contain secrets. Start with `docker compose -f docker-compose.prod.yml -f release.yml up -d` and verify feedback in Artemis.

**To roll back**, stop the replacement without deleting volumes. Restore the database backup if needed. From the old checkout with the original project name and configuration, start the saved images without pulling any tags.

```bash
docker compose -f docker-compose.prod.yml -f rollback.yml up -d --pull never --no-build
```

## 🔗 Artemis Compatibility

This table covers releases made from the combined repository. Check the service README above for later releases.

| Artemis Version | EduTelligence Version | Status    |
| --------------- | --------------------- | --------- |
| 10.9.x          | 3.9.x                 | ✅ Stable |
| 10.8.x          | 3.8.x                 | ✅ Stable |
| 10.7.x          | 3.7.x                 | ✅ Stable |
| 10.6.x          | 3.6.x                 | ✅ Stable |
| 10.5.x          | 3.5.x                 | ✅ Stable |
| 10.4.x          | 3.4.x                 | ✅ Stable |
| 10.3.x          | 3.3.x                 | ✅ Stable |
| 10.2.x          | 3.2.x                 | ✅ Stable |
| 10.1.x          | 3.1.x                 | ✅ Stable |
| 10.0.x          | 3.0.x                 | ✅ Stable |

For older versions (Artemis 9.x and 8.x), see the [full compatibility matrix](https://ls1intum.github.io/edutelligence/iris/docs/overview/compatibility/) in the documentation.

## Earlier projects

- [Logos](https://github.com/LogosOSS/Logos)
- [AtlasML archive](https://github.com/ls1intum/atlas-ml-archive)

## License

[MIT](LICENSE)
