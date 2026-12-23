# Unit tests for calculator module

import pytest

calculator = pytest.importorskip(
    "calculator",
    reason="Generated workspace calculator.py is not present."
)

add = calculator.add
subtract = calculator.subtract
multiply = calculator.multiply


@pytest.mark.parametrize(
    "a, b, expected",
    [
        (1, 2, 3),
        (0, 5, 5),
        (-1, -1, -2),
        (3.5, 2.5, 6.0),
        (-3, 7, 4),
    ],
)
def test_add(a, b, expected):
    assert add(a, b) == expected


@pytest.mark.parametrize(
    "a, b, expected",
    [
        (5, 3, 2),
        (0, 0, 0),
        (-2, -3, 1),
        (10.5, 4.5, 6.0),
        (-5, 5, -10),
    ],
)
def test_subtract(a, b, expected):
    assert subtract(a, b) == expected


@pytest.mark.parametrize(
    "a, b, expected",
    [
        (2, 3, 6),
        (0, 10, 0),
        (-2, 4, -8),
        (5.5, 2, 11.0),
        (-3, -3, 9),
    ],
)
def test_multiply(a, b, expected):
    assert multiply(a, b) == expected


def test_type_error_add():
    with pytest.raises(TypeError):
        add("a", 1)


def test_type_error_subtract():
    with pytest.raises(TypeError):
        subtract(1, None)


def test_type_error_multiply():
    with pytest.raises(TypeError):
        multiply([1], 2)
