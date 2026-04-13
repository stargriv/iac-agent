# Task: Create GitHub Copilot Agent that will analyze repository and generate IaC

Build GitHub Copilot Agent that will analyze any given repository and generate Terraform code for the application
  - Taking a repository as an input
  - Analyzes any given repository using GitHub Copilot SDK
  - Results of the analysys are stored in a metadata file (yaml)
  - Based on the metadata we should pick proper Terraform modules
  - Results should be validated via special API and if validation fails we need to re-generate the code (http://127.0.0.1:8000)
  - Terraform code shuld be deployable