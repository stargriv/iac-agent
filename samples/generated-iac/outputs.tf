output "ecs_cluster_name" {
  value       = aws_ecs_cluster.app.name
  description = "ECS cluster name."
}

output "ecr_repository_url" {
  value       = aws_ecr_repository.app.repository_url
  description = "ECR repository URL for the application image."
}

output "ecs_service_name" {
  value       = aws_ecs_service.app.name
  description = "ECS service name."
}

output "service_url" {
  value       = "http://${aws_lb.app.dns_name}"
  description = "HTTP endpoint exposed by the application load balancer."
}

output "vpc_id" {
  value       = module.networking.vpc_id
  description = "VPC created for the generated infrastructure."
}
