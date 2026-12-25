"""Request bodies. Field names are camelCase to match the wire format.

Business validation with staff-facing messages (lengths, ranges, uniqueness)
lives in the routers; these models only guarantee types.
"""

from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, StrictBool, field_validator

Category = Literal["food", "beverage", "shisha"]
Money = Annotated[int, Field(ge=0, le=100_000_000)]


class In(BaseModel):
    model_config = ConfigDict(extra="ignore", str_max_length=2000)


# ---------------------------------------------------------------- auth


class LoginIn(In):
    username: str = Field(max_length=64)
    password: str = Field(max_length=256)
    remember: StrictBool = False


class RefreshIn(In):
    refreshToken: str = Field(max_length=4096)


class ChangePasswordIn(In):
    currentPassword: str = Field(max_length=256)
    newPassword: str = Field(max_length=256)


# ---------------------------------------------------------------- staff


class StaffCreateIn(In):
    name: str = Field(max_length=120)
    username: str = Field(max_length=64)
    password: str = Field(max_length=256)


class StaffUpdateIn(In):
    name: str | None = Field(default=None, max_length=120)
    username: str | None = Field(default=None, max_length=64)
    active: StrictBool | None = None


class ResetPasswordIn(In):
    password: str = Field(max_length=256)


# ---------------------------------------------------------------- settings


class TableAreaIn(In):
    # Lengths and uniqueness are checked in the router.
    id: str
    name: str
    tables: list[str]


class SettingsUpdateIn(In):
    businessName: str | None = Field(default=None, max_length=120)
    dayStartHour: int | None = None
    timezone: str | None = None
    currency: str | None = None
    tableAreas: list[TableAreaIn] | None = None  # replaces the whole list


# ---------------------------------------------------------------- menu


def _check_url(v: str | None) -> str | None:
    if v is None:
        return None
    v = v.strip()
    if not v:
        return None
    if not (v.startswith("http://") or v.startswith("https://")):
        raise ValueError("Image URL must start with http:// or https://")
    return v


class MenuItemCreateIn(In):
    categoryId: Category
    name: str = Field(max_length=120)
    description: str | None = Field(default=None, max_length=500)
    basePrice: int | None = None  # ignored for shisha flavors (their type sets the price)
    shishaTier: str | None = Field(default=None, max_length=20)  # required for shisha flavors
    section: str | None = None  # food and drinks only; length checked in the router
    available: StrictBool = True
    imageUrl: str | None = None

    _url = field_validator("imageUrl")(_check_url)


class MenuItemUpdateIn(In):
    categoryId: Category | None = None
    name: str | None = Field(default=None, max_length=120)
    description: str | None = Field(default=None, max_length=500)
    basePrice: int | None = None
    shishaTier: str | None = Field(default=None, max_length=20)
    section: str | None = None
    available: StrictBool | None = None
    imageUrl: str | None = None

    _url = field_validator("imageUrl")(_check_url)


class ShishaTierUpdateIn(In):
    name: str | None = Field(default=None, max_length=60)
    price: int | float | None = None  # checked in the router for a whole number above 0


# ---------------------------------------------------------------- customers


class CustomerIn(In):
    name: str = Field(max_length=120)


# ---------------------------------------------------------------- orders


class OrderCreateIn(In):
    customerId: str | None = Field(default=None, max_length=64)
    newCustomerName: str | None = Field(default=None, max_length=120)
    tableNumber: str | None = Field(default=None, max_length=20)


class OrderUpdateIn(In):
    """Every field is optional; a field left out keeps its value (see model_fields_set)."""

    customerId: str | None = Field(default=None, max_length=64)
    newCustomerName: str | None = Field(default=None, max_length=120)
    tableNumber: str | None = Field(default=None, max_length=20)
    # An amount, or null for the usual charge; checked in the router.
    serviceCharge: Any = None


class AddMenuItemIn(In):
    kind: Literal["menu"]
    menuItemId: str = Field(max_length=64)
    quantity: int = Field(ge=1, le=1000)
    unitPrice: Money | None = None
    notes: str | None = Field(default=None, max_length=300)


class AddShishaIn(In):
    kind: Literal["shisha"]
    # Limits (1 to 3 distinct flavors, price >= 0) are checked in the router,
    # in the order the API documents.
    flavorIds: list[Annotated[str, Field(max_length=64)]] = Field(max_length=20)
    quantity: int = Field(ge=1, le=1000)
    unitPrice: Annotated[int, Field(le=100_000_000)] | None = None  # defaults to the type's price
    notes: str | None = Field(default=None, max_length=300)


AddItemIn = Annotated[AddMenuItemIn | AddShishaIn, Field(discriminator="kind")]


class LinePatchIn(In):
    quantity: int | None = Field(default=None, le=1000)
    unitPrice: Money | None = None


class RemoveLineIn(In):
    reason: str | None = Field(default=None, max_length=300)


class CheckoutIn(In):
    method: Literal["cash", "online"]
    amountReceived: Money


class CancelIn(In):
    reason: str | None = Field(default=None, max_length=300)
