"""Language-neutral intermediate representation of the generated code."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from .ktypes import KType


@dataclass
class Property:
    json_name: str
    name: str
    type: KType
    required: bool
    description: str = ""
    deprecated: bool = False
    override: bool = False
    default_literal: str | None = None  # Kotlin expression used as default value


@dataclass
class DataClassModel:
    name: str
    properties: list[Property]
    description: str = ""
    deprecated: bool = False
    implements: list[str] = field(default_factory=list)


@dataclass
class EnumConstant:
    name: str
    value: Any


@dataclass
class EnumModel:
    name: str
    value_type: KType
    constants: list[EnumConstant]
    description: str = ""
    deprecated: bool = False


@dataclass
class SubType:
    class_name: str
    discriminator_value: str | None


@dataclass
class SealedModel:
    """A polymorphic type rendered as a Jackson-annotated sealed interface."""

    name: str
    discriminator: str | None  # None -> Jackson DEDUCTION
    subtypes: list[SubType]
    properties: list[Property] = field(default_factory=list)
    existing_property: bool = False
    description: str = ""
    deprecated: bool = False


@dataclass
class AliasModel:
    name: str
    target: KType
    description: str = ""
    deprecated: bool = False


Model = DataClassModel | EnumModel | SealedModel | AliasModel


# --- operations -------------------------------------------------------------

PATH, QUERY, HEADER, COOKIE, FORM, PART, BODY = (
    "path",
    "query",
    "header",
    "cookie",
    "form",
    "part",
    "body",
)


@dataclass
class Parameter:
    location: str
    wire_name: str
    name: str
    type: KType
    required: bool
    description: str = ""
    deprecated: bool = False
    explode: bool = True
    style: str = "form"  # form | deepObject | spaceDelimited | pipeDelimited | simple
    content_type: str | None = None  # multipart part content type


@dataclass
class RequestBody:
    kind: str  # json | form | multipart | text | binary | other
    content_type: str
    parameter: Parameter | None  # json/text/binary/other: the body argument
    fields: list[Parameter] = field(default_factory=list)  # form/multipart


@dataclass
class ResponseBody:
    type: KType | None  # None -> no body (Unit)
    content_type: str | None


@dataclass
class Operation:
    name: str
    method: str
    path: str
    operation_id: str | None
    summary: str
    description: str
    deprecated: bool
    parameters: list[Parameter]
    body: RequestBody | None
    response: ResponseBody

    @property
    def uses_deep_object(self) -> bool:
        return any(param.style == "deepObject" for param in self.all_parameters)

    @property
    def all_parameters(self) -> list[Parameter]:
        params = list(self.parameters)
        if self.body is not None:
            if self.body.parameter is not None:
                params.append(self.body.parameter)
            params.extend(self.body.fields)
        return params


@dataclass
class Service:
    name: str
    description: str
    operations: list[Operation]


@dataclass
class Api:
    title: str
    version: str
    description: str
    base_url: str
    models: list[Model]
    services: list[Service]
    warnings: list[str] = field(default_factory=list)
