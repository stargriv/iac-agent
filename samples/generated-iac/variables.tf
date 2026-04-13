variable "aws_region" {
  description = "AWS region for the deployment."
  type        = string
  default     = "us-east-1"
}

variable "environment" {
  description = "Environment tag value."
  type        = string
  default     = "dev"
}

variable "owner" {
  description = "Owner tag value."
  type        = string
  default     = "platform-team"
}

variable "app_name" {
  description = "Application name used for resource naming."
  type        = string
  default     = "samples"
}

variable "vpc_cidr" {
  description = "CIDR block for the generated application VPC."
  type        = string
  default     = "10.42.0.0/16"
}

variable "container_image" {
  description = "Container image URI to deploy."
  type        = string
}

variable "container_port" {
  description = "Exposed application port."
  type        = number
  default     = 8000
}

variable "desired_count" {
  description = "Desired number of ECS tasks."
  type        = number
  default     = 1
}

variable "cpu" {
  description = "CPU units for the ECS task."
  type        = number
  default     = 256
}

variable "memory" {
  description = "Memory in MiB for the ECS task."
  type        = number
  default     = 512
}
