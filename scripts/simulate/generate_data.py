#!/usr/bin/env python3
"""
Test Data Generator for Tour Data API

Reads a YAML scenario configuration and generates tour-specific data
(TourRider, Ride, CheckIn) using existing rider profiles and tour master
data from DynamoDB.

Shared tables (RiderProfile, TourMaster) are READ-ONLY — the script fetches
existing profiles and validates the tour exists. Only tour-specific table
data is generated and written.

This script is the entry point. Each scenario type has its own module beside it
(``tour_data``, ``personal_code``, ``event_data``, ``tour_registration``).

Usage:
    # Generate and load data to DynamoDB
    python scripts/simulate/generate_data.py \\
        --scenario scripts/simulate/scenarios/tot_2026.yaml

    # Include today's ride check-ins (default skips them)
    python scripts/simulate/generate_data.py \\
        --scenario scripts/simulate/scenarios/tot_2026.yaml \\
        --include-today-checkins

    # Generate/load check-ins for today's ride only
    python scripts/simulate/generate_data.py \\
        --scenario scripts/simulate/scenarios/tot_2026.yaml \\
        --today-checkins-only

    # Dry run - output JSON files without writing to DynamoDB
    python scripts/simulate/generate_data.py \\
        --scenario scripts/simulate/scenarios/tot_2026.yaml --dry-run

    # Clean existing tour data before loading
    python scripts/simulate/generate_data.py \\
        --scenario scripts/simulate/scenarios/tot_2026.yaml --clean

    # Only clean, don't generate new data
    python scripts/simulate/generate_data.py \\
        --scenario scripts/simulate/scenarios/tot_2026.yaml --clean-only

    # Verbose output (DEBUG level) for verification; default level is INFO
    python scripts/simulate/generate_data.py \\
        --scenario scripts/simulate/scenarios/tot_2026.yaml --debug-enabled

Output is emitted through the standard ``logging`` module to the console
(stderr) only. The level is INFO by default and DEBUG with ``--debug-enabled``.

Prerequisites:
    - Python 3.11+, boto3, pyyaml
    - AWS credentials configured
    - Tour must be provisioned (tables created via provision_tour.py or API)
    - Rider profiles must exist in RiderProfile table
"""

import argparse

import yaml

from sim_common import (
    SCENARIO_TYPE_EVENT_DATA,
    SCENARIO_TYPE_PERSONAL_CODE,
    SCENARIO_TYPE_TOUR_DATA,
    SCENARIO_TYPE_TOUR_REGISTRATION,
    configure_logging,
    get_scenario_type,
    logger,
)
from event_data import run_event_data_scenario
from personal_code import run_personal_code_scenario
from tour_data import run_tour_data_scenario
from tour_registration import run_tour_registration_scenario

# ============================================================================
# MAIN
# ============================================================================


def main():

    parser = argparse.ArgumentParser(
        description="Generate and load tour-specific test data for Tour Data API",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  # Load test data to DynamoDB
  python scripts/simulate/generate_data.py \\
      --scenario scripts/simulate/scenarios/tot_2026.yaml

  # Dry run - output JSON files only
  python scripts/simulate/generate_data.py \\
      --scenario scripts/simulate/scenarios/tot_2026.yaml --dry-run

  # Clean existing data before loading
  python scripts/simulate/generate_data.py \\
      --scenario scripts/simulate/scenarios/tot_2026.yaml --clean

  # Only clean, don't generate
  python scripts/simulate/generate_data.py \\
      --scenario scripts/simulate/scenarios/tot_2026.yaml --clean-only

  # Include today's check-ins
  python scripts/simulate/generate_data.py \\
      --scenario scripts/simulate/scenarios/tot_2026.yaml --include-today-checkins

  # Generate check-ins only for today's ride
  python scripts/simulate/generate_data.py \\
      --scenario scripts/simulate/scenarios/tot_2026.yaml --today-checkins-only

Note: RiderProfile and TourMaster data must already exist in DynamoDB.
      This script only generates tour-specific data (TourRider, Ride, CheckIn).
        """,
    )

    parser.add_argument(
        "--scenario",
        required=True,
        help="Path to scenario YAML file",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Output JSON files instead of writing to DynamoDB",
    )
    parser.add_argument(
        "--clean",
        action="store_true",
        help="Clean existing tour-specific data before loading",
    )
    parser.add_argument(
        "--clean-only",
        action="store_true",
        help=(
            "Only clean data, do not generate or load. Not with --dry-run; "
            "not for personal_code_update."
        ),
    )
    parser.add_argument(
        "--region",
        default=None,
        help="AWS region (overrides scenario config)",
    )
    parser.add_argument(
        "--output-dir",
        default="scripts/simulate/output",
        help="Output directory for --dry-run JSON files (default: scripts/simulate/output)",
    )
    parser.add_argument(
        "--include-today-checkins",
        action="store_true",
        help=(
            "Generate check-ins for today's ride as well. "
            "Default is to skip today's ride check-ins."
        ),
    )
    parser.add_argument(
        "--today-checkins-only",
        action="store_true",
        help=(
            "Generate/load check-ins for today's ride only "
            "(does not write TourRider or Ride data)."
        ),
    )
    parser.add_argument(
        "--include-in-progress",
        action="store_true",
        help=(
            "For event_data_generation scenarios: seed today's occurrence(s) "
            "with the partial activity records from the scenario's 'in_progress' "
            "config, instead of leaving them freshly PLANNED with no scans."
        ),
    )
    parser.add_argument(
        "--in-progress-only",
        action="store_true",
        help=(
            "For event_data_generation scenarios: only (re)populate today's "
            "occurrence(s) and their in-progress activity records; skips "
            "event/hotel/room-allocation and historical-occurrence writes. "
            "Implies --include-in-progress."
        ),
    )

    parser.add_argument(
        "--debug-enabled",
        action="store_true",
        help="Enable DEBUG level logging for verification (default level is INFO).",
    )

    args = parser.parse_args()
    configure_logging(args.debug_enabled)

    if args.dry_run and args.clean_only:
        # Cleaning deletes data, which a dry run must never do.
        parser.error("--dry-run cannot be combined with --clean-only")

    if args.today_checkins_only and args.clean_only:
        parser.error("--today-checkins-only cannot be combined with --clean-only")

    if args.today_checkins_only and args.clean:
        parser.error("--today-checkins-only cannot be combined with --clean")

    if args.today_checkins_only:
        args.include_today_checkins = True

    if args.in_progress_only and args.clean_only:
        parser.error("--in-progress-only cannot be combined with --clean-only")

    if args.in_progress_only and args.clean:
        parser.error("--in-progress-only cannot be combined with --clean")

    if args.in_progress_only:
        args.include_in_progress = True

    logger.debug("Debug mode enabled")
    logger.debug("  Scenario file: %s", args.scenario)
    logger.debug("  Today check-ins only: %s", args.today_checkins_only)
    logger.debug("  Include in progress: %s", args.include_in_progress)
    logger.debug("  In progress only: %s", args.in_progress_only)

    # Load scenario
    with open(args.scenario, encoding="utf-8") as f:
        config = yaml.safe_load(f)

    aws_config = config.get("aws", {})
    stack_name = aws_config.get("stack_name", "dev")
    region = args.region or aws_config.get("region")
    seed = config.get("options", {}).get("seed", 42)

    scenario_type = get_scenario_type(config)
    if scenario_type == SCENARIO_TYPE_PERSONAL_CODE:
        run_personal_code_scenario(args, config, stack_name, region, seed)
        return

    if scenario_type == SCENARIO_TYPE_TOUR_DATA:
        run_tour_data_scenario(args, config, stack_name, region, seed)
        return

    if scenario_type == SCENARIO_TYPE_EVENT_DATA:
        run_event_data_scenario(args, config, stack_name, region, seed)
        return

    if scenario_type == SCENARIO_TYPE_TOUR_REGISTRATION:
        run_tour_registration_scenario(args, config, stack_name, region, seed)
        return

    raise ValueError(f"Unsupported scenario.type: {scenario_type}")


if __name__ == "__main__":
    main()
