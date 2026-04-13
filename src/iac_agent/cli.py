from __future__ import annotations

import argparse
from pathlib import Path

from .pipeline import GenerationPipeline


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="iac-agent",
        description="Analyze a repository with GitHub Copilot and generate deployable Terraform.",
    )
    parser.add_argument(
        "repository",
        help="Path or git URL for the application repository to analyze.",
    )
    parser.add_argument(
        "--output-dir",
        default="generated-iac",
        help="Directory where metadata and Terraform files will be written.",
    )
    parser.add_argument(
        "--analysis-mode",
        choices=("copilot", "heuristic"),
        default="copilot",
        help="Use Copilot SDK analysis or deterministic local heuristics.",
    )
    parser.add_argument(
        "--model",
        default="gpt-5.4",
        help="Copilot model to use when analysis-mode=copilot.",
    )
    parser.add_argument(
        "--validation-endpoint",
        default="http://127.0.0.1:8000",
        help="Base URL for the Terraform validation API.",
    )
    parser.add_argument(
        "--max-validation-attempts",
        type=int,
        default=3,
        help="Maximum number of generation attempts after validator feedback.",
    )
    return parser


def main() -> None:
    parser = build_parser()
    args = parser.parse_args()

    pipeline = GenerationPipeline(
        analysis_mode=args.analysis_mode,
        model=args.model,
        validation_endpoint=args.validation_endpoint,
        max_validation_attempts=args.max_validation_attempts,
    )
    metadata, validation = pipeline.run(args.repository, args.output_dir)

    print(f"Generated Terraform in {Path(args.output_dir).resolve()}")
    print(f"Metadata file: {Path(args.output_dir).resolve() / 'metadata.yaml'}")
    print(f"Validation: {validation.summary}")
    print(f"Selected modules: {', '.join(module.name for module in metadata.selected_modules)}")


if __name__ == "__main__":
    main()
