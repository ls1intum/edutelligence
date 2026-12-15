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

1. Record the current Compose project name, PostgreSQL volume and image digests. Back up the database and configuration. Keep the existing checkout for rollback.
2. Use the root of the [Athena checkout](https://github.com/ls1intum/Athena) in place of the old `athena/` subdirectory. Restore your `deployments.ini` and `modules.ini` there and keep the same environment files, domain and TLS paths. See the [Docker setup](https://ls1intum.github.io/Athena/docs/dev/run/docker/#published-images).
3. Set `ATHENA_TAG` explicitly to the version you tested. The default changed from `develop` to `v3.9`. Set `COMPOSE_PROJECT_NAME` to the recorded project name and run `docker compose -f docker-compose.prod.yml config` in a private terminal. The output may contain secrets. Verify the image digests, resolved mounts and original `postgres_data` volume before starting the replacement.
4. Test feedback on a separate installation with a copy of the database. If the switch fails, stop the replacement and use the previous checkout, configuration and images. Restore the backup if the data changed.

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
