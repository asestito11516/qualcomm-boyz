"""Interactive menu for trying station safety limits against mock hardware."""
import argparse

from .executor import SafeCommandExecutor
from .limits import load_limits
from .logging_config import configure_logging
from .mock_hardware import MockHardware
from .validator import SafetyValidator


def print_limits(limits, hardware):
    print()
    print("=" * 60)
    print("CURRENT STATION SAFETY LIMITS")
    print("=" * 60)
    print(f"Station: {limits.station_id}")
    print(f"Max voltage: {limits.max_voltage_v} V")
    print(f"Max current: {limits.max_current_a} A")
    print(f"Allowed pins: {list(limits.allowed_pins)}")
    print(f"Temperature ceiling: {limits.temperature_ceiling_c} C")
    print(f"Max retries: {limits.max_retries}")
    print(f"Current mock temperature: {hardware.get_temperature_c()} C")
    print()


def run_command(executor, command):
    print()
    print("Command being checked:")
    print(command)

    result = executor.execute(command)

    print()

    if result.status == "executed":
        print("RESULT: ALLOWED")
        print("The command passed all configured safety checks.")
    else:
        print("RESULT: BLOCKED")
        print(f"Reason: {result.reason}")

    print()


def get_float(prompt):
    while True:
        try:
            return float(input(prompt))
        except ValueError:
            print("Please enter a valid number.")


def get_int(prompt):
    while True:
        try:
            return int(input(prompt))
        except ValueError:
            print("Please enter a valid integer.")


def demonstrate_conservative_defaults():
    print()
    print("=" * 60)
    print("CONSERVATIVE DEFAULTS DEMO")
    print("=" * 60)
    print("No station limits file is being supplied.")
    print()

    default_limits = load_limits()

    print("Default limits:")
    print(f"Max voltage: {default_limits.max_voltage_v} V")
    print(f"Max current: {default_limits.max_current_a} A")
    print(f"Allowed pins: {list(default_limits.allowed_pins)}")
    print(
        f"Temperature ceiling: "
        f"{default_limits.temperature_ceiling_c} C"
    )
    print(f"Max retries: {default_limits.max_retries}")

    validator = SafetyValidator(default_limits)

    hardware = MockHardware(
        temperature_c=25.0
    )

    executor = SafeCommandExecutor(
        validator,
        hardware,
    )

    command = {
        "action": "set_output",
        "pin": 3,
        "voltage_v": 3.0,
        "current_a": 0.01,
    }

    print()
    print("Attempting a normal hardware command with no config file:")

    run_command(
        executor,
        command,
    )

    print(
        "Commands that reached hardware:",
        len(hardware.executed_commands),
    )

    if len(hardware.executed_commands) == 0:
        print(
            "PASS: No command reached hardware when "
            "no limits file was supplied."
        )

    print()


def main(argv=None):
    parser = argparse.ArgumentParser(prog="teststation safety-demo", description=__doc__)
    parser.add_argument("--limits", default="config/stations/station_1.json")
    args = parser.parse_args(argv)

    configure_logging()

    limits = load_limits(
        args.limits
    )

    validator = SafetyValidator(limits)

    hardware = MockHardware(
        temperature_c=25.0
    )

    executor = SafeCommandExecutor(
        validator,
        hardware,
    )

    while True:
        print()
        print("=" * 60)
        print("AGENTIC TEST STATION SAFETY DEMO")
        print("=" * 60)
        print("1. Set output")
        print("2. Read pin")
        print("3. Retry test")
        print("4. Change mock temperature")
        print("5. Show safety limits")
        print("6. Show commands that reached hardware")
        print("7. Demonstrate conservative defaults")
        print("8. Exit")
        print()

        choice = input("Choose an option: ").strip()

        if choice == "1":
            pin = get_int(
                "Enter pin number: "
            )

            voltage = get_float(
                "Enter voltage (V): "
            )

            current = get_float(
                "Enter current (A): "
            )

            command = {
                "action": "set_output",
                "pin": pin,
                "voltage_v": voltage,
                "current_a": current,
            }

            run_command(
                executor,
                command,
            )

        elif choice == "2":
            pin = get_int(
                "Enter pin number: "
            )

            command = {
                "action": "read_pin",
                "pin": pin,
            }

            run_command(
                executor,
                command,
            )

        elif choice == "3":
            retries = get_int(
                "Enter retry count: "
            )

            command = {
                "action": "retry_test",
                "retry_count": retries,
            }

            run_command(
                executor,
                command,
            )

        elif choice == "4":
            temperature = get_float(
                "Enter new mock temperature (C): "
            )

            hardware.set_temperature_c(
                temperature
            )

            print()
            print(
                f"Mock temperature updated to "
                f"{hardware.get_temperature_c()} C"
            )
            print()

        elif choice == "5":
            print_limits(
                limits,
                hardware,
            )

        elif choice == "6":
            print()
            print("=" * 60)
            print("COMMANDS THAT ACTUALLY REACHED HARDWARE")
            print("=" * 60)

            if not hardware.executed_commands:
                print(
                    "No commands have reached hardware yet."
                )
            else:
                for index, command in enumerate(
                    hardware.executed_commands,
                    start=1,
                ):
                    print(
                        f"{index}. {command}"
                    )

            print()

        elif choice == "7":
            demonstrate_conservative_defaults()

        elif choice == "8":
            print()
            print("Demo finished.")
            print(
                "Rejected commands were logged to "
                "logs/safety.log"
            )
            break

        else:
            print()
            print(
                "Invalid option. Choose 1 through 8."
            )


if __name__ == "__main__":
    main()