from __future__ import annotations

from .models import ApplicationMetadata, ModuleSelection


def select_modules(metadata: ApplicationMetadata) -> list[ModuleSelection]:
    modules: list[ModuleSelection] = []
    uses_static_delivery = metadata.service_type == "static-site" or metadata.compute_platform == "s3-static"
    needs_networking = not uses_static_delivery or metadata.needs_database

    if needs_networking:
        modules.append(
            ModuleSelection(
                name="networking",
                reason="Application workloads and managed databases need a VPC with public and private subnets.",
                source="terraform-aws-modules/vpc/aws",
                version="~> 5.0",
            )
        )

    if uses_static_delivery:
        modules.append(
            ModuleSelection(
                name="static_site",
                reason="Static assets are best deployed to an S3-backed site footprint.",
                source="terraform-aws-modules/s3-bucket/aws",
                version="~> 4.0",
            )
        )
    else:
        modules.append(
            ModuleSelection(
                name="container_service",
                reason="Service workloads fit an ECS Fargate deployment profile with ECR, ALB, and ECS resources.",
            )
        )

    if metadata.needs_database and metadata.database_engine in {"postgres", "mysql"}:
        modules.append(
            ModuleSelection(
                name="relational_database",
                reason=f"Repository signals indicate a managed {metadata.database_engine} database is required.",
                source="terraform-aws-modules/rds/aws",
                version="~> 6.0",
            )
        )
    elif metadata.needs_database and metadata.database_engine == "mongodb":
        modules.append(
            ModuleSelection(
                name="document_database",
                reason="Repository signals indicate a MongoDB-compatible managed database is required.",
            )
        )

    return modules
