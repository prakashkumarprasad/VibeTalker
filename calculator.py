# Simple command-line calculator

def calculate(num1, operator, num2):
    """Perform basic arithmetic based on the operator.

    Args:
        num1 (float): First operand.
        operator (str): One of '+', '-', '*', '/'.
        num2 (float): Second operand.

    Returns:
        float: Result of the operation.
    """
    if operator == '+':
        return num1 + num2
    elif operator == '-':
        return num1 - num2
    elif operator == '*':
        return num1 * num2
    elif operator == '/':
        if num2 == 0:
            raise ZeroDivisionError("Cannot divide by zero.")
        return num1 / num2
    else:
        raise ValueError(f"Unsupported operator: {operator}")


def main():
    print("Simple Calculator")
    try:
        num1 = float(input("Enter the first number: "))
        operator = input("Enter an operator (+, -, *, /): ").strip()
        num2 = float(input("Enter the second number: "))
        result = calculate(num1, operator, num2)
    except ValueError as ve:
        print(f"Error: {ve}")
        return
    except ZeroDivisionError as zde:
        print(f"Error: {zde}")
        return
    except Exception as e:
        print(f"Unexpected error: {e}")
        return
    else:
        print(f"Result: {result}")


if __name__ == "__main__":
    main()
