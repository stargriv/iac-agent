from __future__ import annotations

import json
import re
import shutil
import subprocess
import tempfile
from pathlib import Path
from textwrap import dedent

from .models import ApplicationMetadata


class TerraformGenerator:
    def generate_files(
        self,
        metadata: ApplicationMetadata,
        repair_hints: set[str] | None = None,
    ) -> dict[str, str]:
        repair_hints = repair_hints or set()
        module_names = {module.name for module in metadata.selected_modules}

        files = {
            "versions.tf": self._versions_tf(),
            "variables.tf": self._variables_tf(metadata, module_names),
            "main.tf": self._main_tf(metadata, module_names, repair_hints),
            "outputs.tf": self._outputs_tf(metadata, module_names),
        }
        return self._format_files(files)

    def combined_terraform(
        self,
        metadata: ApplicationMetadata,
        repair_hints: set[str] | None = None,
        *,
        files: dict[str, str] | None = None,
    ) -> str:
        files = files or self.generate_files(metadata, repair_hints=repair_hints)
        ordered_names = self._combined_file_order(files, repair_hints or set())
        return "\n\n".join(files[name].strip() for name in ordered_names)

    def _versions_tf(self) -> str:
        return (
            dedent(
                """
                terraform {
                  required_version = ">= 1.5.0"

                  required_providers {
                    aws = {
                      source  = "hashicorp/aws"
                      version = "~> 5.0"
                    }
                  }
                }
                """
            ).strip()
            + "\n"
        )

    def _variables_tf(self, metadata: ApplicationMetadata, module_names: set[str]) -> str:
        port = metadata.ports[0] if metadata.ports else 8080
        environment_name = _hcl_string(metadata.environment_name)
        owner = _hcl_string(metadata.owner)
        application_name = _hcl_string(metadata.application_name)
        database_name = _hcl_string(metadata.application_name.replace("-", "_"))
        chunks = [
            dedent(
                f"""
                variable "aws_region" {{
                  description = "AWS region for the deployment."
                  type        = string
                  default     = "us-east-1"
                }}

                variable "environment" {{
                  description = "Environment tag value."
                  type        = string
                  default     = {environment_name}
                }}

                variable "owner" {{
                  description = "Owner tag value."
                  type        = string
                  default     = {owner}
                }}

                variable "app_name" {{
                  description = "Application name used for resource naming."
                  type        = string
                  default     = {application_name}
                }}
                """
            ).strip()
        ]

        if "networking" in module_names:
            chunks.append(
                dedent(
                    """
                    variable "vpc_cidr" {
                      description = "CIDR block for the generated application VPC."
                      type        = string
                      default     = "10.42.0.0/16"
                    }
                    """
                ).strip()
            )

        if "container_service" in module_names:
            container_port_variable = (
                dedent(
                    f"""
                    variable "container_port" {{
                      description = "Exposed application port."
                      type        = number
                      default     = {port}
                    }}
                    """
                ).strip()
                if metadata.service_type != "worker"
                else ""
            )
            chunks.append(
                dedent(
                    f"""
                    variable "container_image" {{
                      description = "Container image URI to deploy."
                      type        = string
                    }}

                    {container_port_variable}

                    variable "desired_count" {{
                      description = "Desired number of ECS tasks."
                      type        = number
                      default     = 1
                    }}

                    variable "cpu" {{
                      description = "CPU units for the ECS task."
                      type        = number
                      default     = 256
                    }}

                    variable "memory" {{
                      description = "Memory in MiB for the ECS task."
                      type        = number
                      default     = 512
                    }}
                    """
                ).strip()
            )

        if "static_site" in module_names:
            chunks.append(
                dedent(
                    """
                    variable "site_bucket_name" {
                      description = "Globally unique S3 bucket name for site assets."
                      type        = string
                    }
                    """
                ).strip()
            )

        if "relational_database" in module_names:
            engine_version = "15.5" if metadata.database_engine == "postgres" else "8.0"
            chunks.append(
                dedent(
                    f"""
                    variable "database_name" {{
                      description = "Initial database name."
                      type        = string
                      default     = {database_name}
                    }}

                    variable "database_username" {{
                      description = "Database administrator username."
                      type        = string
                    }}

                    variable "database_password" {{
                      description = "Database administrator password."
                      type        = string
                      sensitive   = true
                    }}

                    variable "database_engine_version" {{
                      description = "Managed database engine version."
                      type        = string
                      default     = "{engine_version}"
                    }}
                    """
                ).strip()
            )
        elif "document_database" in module_names:
            chunks.append(
                dedent(
                    """
                    variable "database_username" {
                      description = "Document database administrator username."
                      type        = string
                    }

                    variable "database_password" {
                      description = "Document database administrator password."
                      type        = string
                      sensitive   = true
                    }

                    variable "database_engine_version" {
                      description = "Managed document database engine version."
                      type        = string
                      default     = "5.0.0"
                    }
                    """
                ).strip()
            )

        return "\n\n".join(chunks) + "\n"

    def _main_tf(
        self,
        metadata: ApplicationMetadata,
        module_names: set[str],
        repair_hints: set[str],
    ) -> str:
        use_provider_defaults = bool({"force_provider", "force_required_tags"} & repair_hints)

        blocks: list[str] = []
        if "networking" in module_names:
            blocks.append(
                dedent(
                    """
                    data "aws_availability_zones" "available" {
                      state = "available"
                    }
                    """
                ).strip()
            )

        if "networking" in module_names:
            blocks.append(
                "\n".join(
                    [
                        "locals {",
                        "  availability_zones = slice(data.aws_availability_zones.available.names, 0, 2)",
                        "}",
                    ]
                )
            )

        provider_lines = [
            'provider "aws" {',
            "  region = var.aws_region",
        ]
        if use_provider_defaults:
            provider_lines.extend(["", "  default_tags {"])
            provider_lines.extend(self._tag_value_map("    ", key="tags"))
            provider_lines.append("  }")
        provider_lines.append("}")
        blocks.append(self._expand_common_tags("\n".join(provider_lines)))

        if "networking" in module_names:
            blocks.append(
                self._expand_common_tags(
                    dedent(
                        """
                    module "networking" {
                      source  = "terraform-aws-modules/vpc/aws"
                      version = "~> 5.0"

                      name = "${var.app_name}-${var.environment}"
                      cidr = var.vpc_cidr
                      azs  = local.availability_zones

                      public_subnets  = [for index, az in local.availability_zones : cidrsubnet(var.vpc_cidr, 4, index)]
                      private_subnets = [for index, az in local.availability_zones : cidrsubnet(var.vpc_cidr, 4, index + 8)]

                      enable_nat_gateway   = true
                      single_nat_gateway   = true
                      enable_dns_hostnames = true
                      enable_dns_support   = true

                      public_subnet_tags = {
                        Tier = "public"
                      }

                      private_subnet_tags = {
                        Tier = "private"
                      }

                      tags = local.common_tags
                    }
                    """
                    ).strip()
                )
            )

        if "container_service" in module_names:
            blocks.extend(self._container_service_blocks(metadata))

        if "static_site" in module_names:
            blocks.append(
                self._expand_common_tags(
                    dedent(
                        """
                    module "static_site" {
                      source  = "terraform-aws-modules/s3-bucket/aws"
                      version = "~> 4.0"

                      bucket = var.site_bucket_name

                      website = {
                        index_document = "index.html"
                        error_document = "index.html"
                      }

                      block_public_acls       = false
                      block_public_policy     = false
                      ignore_public_acls      = false
                      restrict_public_buckets = false

                      attach_policy = true
                      policy = jsonencode({
                        Version = "2012-10-17"
                        Statement = [
                          {
                            Sid       = "PublicReadGetObject"
                            Effect    = "Allow"
                            Principal = "*"
                            Action    = ["s3:GetObject"]
                            Resource  = "arn:aws:s3:::${var.site_bucket_name}/*"
                          }
                        ]
                      })

                      tags = local.common_tags
                    }
                    """
                    ).strip()
                )
            )

        if "relational_database" in module_names:
            engine = "postgres" if metadata.database_engine == "postgres" else "mysql"
            database_port = 5432 if engine == "postgres" else 3306
            family = "postgres15" if engine == "postgres" else "mysql8.0"
            major_version = "15" if engine == "postgres" else "8.0"
            ingress_block = (
                f"""
                      ingress {{
                        from_port       = {database_port}
                        to_port         = {database_port}
                        protocol        = "tcp"
                        security_groups = [aws_security_group.app.id]
                      }}
                """.strip()
                if "container_service" in module_names
                else f"""
                      ingress {{
                        from_port   = {database_port}
                        to_port     = {database_port}
                        protocol    = "tcp"
                        cidr_blocks = [var.vpc_cidr]
                      }}
                """.strip()
            )
            blocks.append(
                self._expand_common_tags(
                    dedent(
                        f"""
                    resource "aws_security_group" "database" {{
                      name        = "${{var.app_name}}-db"
                      description = "Database access for the application."
                      vpc_id      = module.networking.vpc_id

                    {ingress_block}

                      egress {{
                        from_port   = 0
                        to_port     = 0
                        protocol    = "-1"
                        cidr_blocks = ["0.0.0.0/0"]
                      }}

                      tags = local.common_tags
                    }}

                    module "relational_database" {{
                      source  = "terraform-aws-modules/rds/aws"
                      version = "~> 6.0"

                      identifier = "${{var.app_name}}-db"

                      engine               = "{engine}"
                      engine_version       = var.database_engine_version
                      family               = "{family}"
                      major_engine_version = "{major_version}"
                      instance_class       = "db.t3.micro"
                      allocated_storage    = 20
                      port                 = {database_port}

                      db_name  = var.database_name
                      username = var.database_username
                      password = var.database_password

                      create_db_subnet_group = true
                      subnet_ids             = module.networking.private_subnets
                      vpc_security_group_ids = [aws_security_group.database.id]

                      maintenance_window = "Mon:00:00-Mon:03:00"
                      backup_window      = "03:00-06:00"
                      apply_immediately  = true

                      skip_final_snapshot = true
                      deletion_protection = false
                      publicly_accessible = false

                      tags = local.common_tags
                    }}
                    """
                    ).strip()
                )
            )

        if "document_database" in module_names:
            database_port = 27017
            ingress_block = (
                f"""
                      ingress {{
                        from_port       = {database_port}
                        to_port         = {database_port}
                        protocol        = "tcp"
                        security_groups = [aws_security_group.app.id]
                      }}
                """.strip()
                if "container_service" in module_names
                else f"""
                      ingress {{
                        from_port   = {database_port}
                        to_port     = {database_port}
                        protocol    = "tcp"
                        cidr_blocks = [var.vpc_cidr]
                      }}
                """.strip()
            )
            blocks.append(
                self._expand_common_tags(
                    dedent(
                        f"""
                    resource "aws_security_group" "database" {{
                      name        = "${{var.app_name}}-docdb"
                      description = "DocumentDB access for the application."
                      vpc_id      = module.networking.vpc_id

                    {ingress_block}

                      egress {{
                        from_port   = 0
                        to_port     = 0
                        protocol    = "-1"
                        cidr_blocks = ["0.0.0.0/0"]
                      }}

                      tags = local.common_tags
                    }}

                    resource "aws_docdb_subnet_group" "database" {{
                      name       = "${{var.app_name}}-docdb"
                      subnet_ids = module.networking.private_subnets
                      tags       = local.common_tags
                    }}

                    resource "aws_docdb_cluster" "database" {{
                      cluster_identifier      = "${{var.app_name}}-docdb"
                      engine                  = "docdb"
                      engine_version          = var.database_engine_version
                      master_username         = var.database_username
                      master_password         = var.database_password
                      db_subnet_group_name    = aws_docdb_subnet_group.database.name
                      vpc_security_group_ids  = [aws_security_group.database.id]
                      backup_retention_period = 1
                      preferred_backup_window = "03:00-06:00"
                      skip_final_snapshot     = true
                      apply_immediately       = true
                      tags                    = local.common_tags
                    }}

                    resource "aws_docdb_cluster_instance" "database" {{
                      identifier         = "${{var.app_name}}-docdb-1"
                      cluster_identifier = aws_docdb_cluster.database.id
                      instance_class     = "db.t3.medium"
                      apply_immediately  = true
                      tags               = local.common_tags
                    }}
                    """
                    ).strip()
                )
            )

        if "force_anchor_resource" in repair_hints and not {
            "container_service",
            "static_site",
            "relational_database",
            "document_database",
        } & module_names:
            blocks.append(
                self._expand_common_tags(
                    dedent(
                        """
                    resource "aws_cloudwatch_log_group" "anchor" {
                      name              = "/iac/${var.app_name}"
                      retention_in_days = 30
                      tags              = local.common_tags
                    }
                    """
                    ).strip()
                )
            )

        return "\n\n".join(blocks) + "\n"

    def _expand_common_tags(self, block: str) -> str:
        return re.sub(
            r"^(?P<indent>\s*)tags\s*=\s*local\.common_tags$",
            lambda match: self._tag_map(match.group("indent")),
            block,
            flags=re.MULTILINE,
        )

    def _format_files(self, files: dict[str, str]) -> dict[str, str]:
        if shutil.which("terraform") is None:
            return files

        with tempfile.TemporaryDirectory() as tmpdir:
            temp_dir = Path(tmpdir)
            for name, content in files.items():
                (temp_dir / name).write_text(content, encoding="utf-8")

            result = subprocess.run(
                ["terraform", "fmt", "-no-color", str(temp_dir)],
                capture_output=True,
                text=True,
                check=False,
            )
            if result.returncode != 0:
                return files

            return {
                name: (temp_dir / name).read_text(encoding="utf-8")
                for name in files
            }

    def _combined_file_order(self, files: dict[str, str], repair_hints: set[str]) -> list[str]:
        preferred = ["versions.tf", "variables.tf", "main.tf", "outputs.tf"]
        ordered = [name for name in preferred if name in files]
        ordered.extend(name for name in files if name not in ordered)

        if "force_terraform_header" in repair_hints and "versions.tf" in ordered:
            ordered = ["versions.tf", *[name for name in ordered if name != "versions.tf"]]

        return ordered

    def _tag_map(self, indent: str) -> str:
        return "\n".join(self._tag_value_map(indent, key="tags"))

    def _tag_value_map(self, indent: str, *, key: str | None = None) -> list[str]:
        nested = f"{indent}  "
        prefix = f"{key} = " if key else ""
        return [
            f"{indent}{prefix}{{",
            f"{nested}Environment = var.environment",
            f"{nested}Owner       = var.owner",
            f"{nested}Application = var.app_name",
            f"{indent}}}",
        ]

    def _container_service_blocks(self, metadata: ApplicationMetadata) -> list[str]:
        shared_block = self._expand_common_tags(
            dedent(
                """
                data "aws_iam_policy_document" "ecs_task_assume_role" {
                  statement {
                    actions = ["sts:AssumeRole"]

                    principals {
                      type        = "Service"
                      identifiers = ["ecs-tasks.amazonaws.com"]
                    }
                  }
                }

                resource "aws_cloudwatch_log_group" "app" {
                  name              = "/ecs/${var.app_name}"
                  retention_in_days = 30
                  tags              = local.common_tags
                }

                resource "aws_ecr_repository" "app" {
                  name                 = var.app_name
                  image_tag_mutability = "MUTABLE"
                  force_delete         = true

                  image_scanning_configuration {
                    scan_on_push = true
                  }

                  tags = local.common_tags
                }

                resource "aws_iam_role" "ecs_execution" {
                  name               = "${var.app_name}-ecs-execution"
                  assume_role_policy = data.aws_iam_policy_document.ecs_task_assume_role.json
                  tags               = local.common_tags
                }

                resource "aws_iam_role_policy_attachment" "ecs_execution" {
                  role       = aws_iam_role.ecs_execution.name
                  policy_arn = "arn:aws:iam::aws:policy/service-role/AmazonECSTaskExecutionRolePolicy"
                }

                resource "aws_iam_role" "ecs_task" {
                  name               = "${var.app_name}-ecs-task"
                  assume_role_policy = data.aws_iam_policy_document.ecs_task_assume_role.json
                  tags               = local.common_tags
                }

                resource "aws_ecs_cluster" "app" {
                  name = "${var.app_name}-cluster"
                  tags = local.common_tags
                }
                """
            ).strip()
        )

        if metadata.service_type == "worker":
            return [
                shared_block,
                self._expand_common_tags(
                    dedent(
                        """
                        resource "aws_security_group" "app" {
                          name        = "${var.app_name}-ecs"
                          description = "Allow ECS tasks to reach dependent services."
                          vpc_id      = module.networking.vpc_id

                          egress {
                            from_port   = 0
                            to_port     = 0
                            protocol    = "-1"
                            cidr_blocks = ["0.0.0.0/0"]
                          }

                          tags = local.common_tags
                        }
                        """
                    ).strip()
                ),
                self._expand_common_tags(
                    dedent(
                        """
                        resource "aws_ecs_task_definition" "app" {
                          family                   = var.app_name
                          requires_compatibilities = ["FARGATE"]
                          network_mode             = "awsvpc"
                          cpu                      = tostring(var.cpu)
                          memory                   = tostring(var.memory)
                          execution_role_arn       = aws_iam_role.ecs_execution.arn
                          task_role_arn            = aws_iam_role.ecs_task.arn

                          container_definitions = jsonencode([
                            {
                              name      = var.app_name
                              image     = var.container_image
                              essential = true
                              logConfiguration = {
                                logDriver = "awslogs"
                                options = {
                                  awslogs-group         = aws_cloudwatch_log_group.app.name
                                  awslogs-region        = var.aws_region
                                  awslogs-stream-prefix = var.app_name
                                }
                              }
                            }
                          ])

                          tags = local.common_tags
                        }
                        """
                    ).strip()
                ),
                self._expand_common_tags(
                    dedent(
                        """
                        resource "aws_ecs_service" "app" {
                          name            = "${var.app_name}-service"
                          cluster         = aws_ecs_cluster.app.id
                          task_definition = aws_ecs_task_definition.app.arn
                          desired_count   = var.desired_count
                          launch_type     = "FARGATE"

                          network_configuration {
                            subnets          = module.networking.private_subnets
                            security_groups  = [aws_security_group.app.id]
                            assign_public_ip = false
                          }

                          tags = local.common_tags
                        }
                        """
                    ).strip()
                ),
            ]

        return [
            shared_block,
            self._expand_common_tags(
                dedent(
                    """
                    resource "aws_security_group" "alb" {
                      name        = "${var.app_name}-alb"
                      description = "Allow inbound traffic to the application load balancer."
                      vpc_id      = module.networking.vpc_id

                      ingress {
                        from_port   = 80
                        to_port     = 80
                        protocol    = "tcp"
                        cidr_blocks = ["0.0.0.0/0"]
                      }

                      egress {
                        from_port   = 0
                        to_port     = 0
                        protocol    = "-1"
                        cidr_blocks = ["0.0.0.0/0"]
                      }

                      tags = local.common_tags
                    }

                    resource "aws_security_group" "app" {
                      name        = "${var.app_name}-ecs"
                      description = "Allow application traffic from the load balancer to ECS tasks."
                      vpc_id      = module.networking.vpc_id

                      ingress {
                        from_port       = var.container_port
                        to_port         = var.container_port
                        protocol        = "tcp"
                        security_groups = [aws_security_group.alb.id]
                      }

                      egress {
                        from_port   = 0
                        to_port     = 0
                        protocol    = "-1"
                        cidr_blocks = ["0.0.0.0/0"]
                      }

                      tags = local.common_tags
                    }

                    resource "aws_lb" "app" {
                      name               = substr("${var.app_name}-${var.environment}", 0, 32)
                      internal           = false
                      load_balancer_type = "application"
                      security_groups    = [aws_security_group.alb.id]
                      subnets            = module.networking.public_subnets
                      tags               = local.common_tags
                    }

                    resource "aws_lb_target_group" "app" {
                      name        = substr("${var.app_name}-${var.environment}", 0, 32)
                      port        = var.container_port
                      protocol    = "HTTP"
                      target_type = "ip"
                      vpc_id      = module.networking.vpc_id

                      health_check {
                        path                = "/"
                        matcher             = "200-499"
                        healthy_threshold   = 2
                        unhealthy_threshold = 3
                      }

                      tags = local.common_tags
                    }

                    resource "aws_lb_listener" "http" {
                      load_balancer_arn = aws_lb.app.arn
                      port              = 80
                      protocol          = "HTTP"

                      default_action {
                        type             = "forward"
                        target_group_arn = aws_lb_target_group.app.arn
                      }

                      tags = local.common_tags
                    }
                    """
                ).strip()
            ),
            self._expand_common_tags(
                dedent(
                    """
                    resource "aws_ecs_task_definition" "app" {
                      family                   = var.app_name
                      requires_compatibilities = ["FARGATE"]
                      network_mode             = "awsvpc"
                      cpu                      = tostring(var.cpu)
                      memory                   = tostring(var.memory)
                      execution_role_arn       = aws_iam_role.ecs_execution.arn
                      task_role_arn            = aws_iam_role.ecs_task.arn

                      container_definitions = jsonencode([
                        {
                          name      = var.app_name
                          image     = var.container_image
                          essential = true
                          portMappings = [
                            {
                              containerPort = var.container_port
                              hostPort      = var.container_port
                              protocol      = "tcp"
                            }
                          ]
                          logConfiguration = {
                            logDriver = "awslogs"
                            options = {
                              awslogs-group         = aws_cloudwatch_log_group.app.name
                              awslogs-region        = var.aws_region
                              awslogs-stream-prefix = var.app_name
                            }
                          }
                        }
                      ])

                      tags = local.common_tags
                    }
                    """
                ).strip()
            ),
            self._expand_common_tags(
                dedent(
                    """
                    resource "aws_ecs_service" "app" {
                      name            = "${var.app_name}-service"
                      cluster         = aws_ecs_cluster.app.id
                      task_definition = aws_ecs_task_definition.app.arn
                      desired_count   = var.desired_count
                      launch_type     = "FARGATE"

                      network_configuration {
                        subnets          = module.networking.private_subnets
                        security_groups  = [aws_security_group.app.id]
                        assign_public_ip = false
                      }

                      load_balancer {
                        target_group_arn = aws_lb_target_group.app.arn
                        container_name   = var.app_name
                        container_port   = var.container_port
                      }

                      depends_on = [aws_lb_listener.http]

                      tags = local.common_tags
                    }
                    """
                ).strip()
            ),
        ]

    def _outputs_tf(self, metadata: ApplicationMetadata, module_names: set[str]) -> str:
        outputs: list[str] = []
        if "container_service" in module_names:
            outputs.extend(
                [
                    dedent(
                        """
                        output "ecs_cluster_name" {
                          value       = aws_ecs_cluster.app.name
                          description = "ECS cluster name."
                        }
                        """
                    ).strip(),
                    dedent(
                        """
                        output "ecr_repository_url" {
                          value       = aws_ecr_repository.app.repository_url
                          description = "ECR repository URL for the application image."
                        }
                        """
                    ).strip(),
                    dedent(
                        """
                        output "ecs_service_name" {
                          value       = aws_ecs_service.app.name
                          description = "ECS service name."
                        }
                        """
                    ).strip(),
                ]
            )
            if metadata.service_type != "worker":
                outputs.append(
                    dedent(
                        """
                        output "service_url" {
                          value       = "http://${aws_lb.app.dns_name}"
                          description = "HTTP endpoint exposed by the application load balancer."
                        }
                        """
                    ).strip()
                )
        if "static_site" in module_names:
            outputs.extend(
                [
                    dedent(
                        """
                        output "site_bucket_id" {
                          value       = module.static_site.s3_bucket_id
                          description = "S3 bucket hosting site assets."
                        }
                        """
                    ).strip(),
                    dedent(
                        """
                        output "site_website_endpoint" {
                          value       = format("http://%s.s3-website-%s.amazonaws.com", var.site_bucket_name, var.aws_region)
                          description = "S3 website endpoint for the generated static site."
                        }
                        """
                    ).strip(),
                ]
            )
        if "relational_database" in module_names:
            outputs.append(
                dedent(
                    """
                    output "database_endpoint" {
                      value       = module.relational_database.db_instance_address
                      description = "Managed database endpoint."
                    }
                    """
                ).strip()
            )
        if "document_database" in module_names:
            outputs.append(
                dedent(
                    """
                    output "database_endpoint" {
                      value       = aws_docdb_cluster.database.endpoint
                      description = "Managed document database endpoint."
                    }
                    """
                ).strip()
            )
        if "networking" in module_names:
            outputs.append(
                dedent(
                    """
                    output "vpc_id" {
                      value       = module.networking.vpc_id
                      description = "VPC created for the generated infrastructure."
                    }
                    """
                ).strip()
            )
        return "\n\n".join(outputs) + "\n"


def _hcl_string(value: str) -> str:
    return json.dumps(value, ensure_ascii=True)
