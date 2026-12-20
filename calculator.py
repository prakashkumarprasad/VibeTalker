# Simple command-line calculator

def add(a, b):
    """Return the sum of a and b.

    Args:
        a (int|float): First addend.
        b (int|float): Second addend.

    Returns:
        int|float: The sum of a and b.

    Raises:
        TypeError: If either a or b is not a number.
    """
    if not isinstance(a, (int, float)):
        raise TypeError("'a' must be a number")
    if not isinstance(b, (int, float)):
        raise TypeError("'b' must be a number")
    return a + b

def subtract(a, b):
    """Return the difference of a and b (a - b).

    Args:
        a (int|float): Minuend.
        b (int|float): Subtrahend.

    Returns:
        int|float: The result of a - b.

    Raises:
        TypeError: If either a or b is not a number.
    """
    if not isinstance(a, (int, float)):
        raise TypeError("'a' must be a number")
    if not isinstance(b, (int, float)):
        raise TypeError("'b' must be a number")
    return a - b

def multiply(a, b):
    """Return the product of a and b.

    Args:
        a (int|float): First factor.
        b (int|float): Second factor.

    Returns:
        int|float: The product of a and b.

    Raises:
        TypeError: If either a or b is not a number.
    """
    if not isinstance(a, (int, float)):
        raise TypeError("'a' must be a number")
    if not isinstance(b, (int, float)):
        raise TypeError("'b' must be a number")
    return a * b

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
