"""Codec du conteneur binaire Ableton (signature AB1E5678).

Le conteneur embarque son propre schéma : on lit la description des classes,
puis les valeurs. Aucun offset n'est supposé fixe, car l'ordre des classes
varie d'un fichier à l'autre.
"""

from __future__ import annotations

import struct
from dataclasses import dataclass
from typing import Any, Iterable

OBJECT_CODE = 0x00
BOOL_CODE = 0x10
STRING_CODE = 0x14
SCALAR_FORMATS = {0x11: "<i", 0x12: "<f", 0x17: "<d"}
ARRAY_FORMATS = {0x32: "e", 0x35: "i", 0x40: "f"}

SPARSE_LIST = -1
TYPED_ARRAY = -3


class AsdFormatError(ValueError):
    """Le contenu ne respecte pas la structure attendue."""


@dataclass(frozen=True)
class TypeRef:
    code: int
    class_name: str = ""


NULL_REF = TypeRef(OBJECT_CODE)


@dataclass(frozen=True)
class ClassDef:
    name: str
    fields: tuple[tuple[str, TypeRef], ...] = ()
    container: int = 0


@dataclass(frozen=True)
class PackedArray:
    """Tableau numérique conservé brut, pour une réécriture sans perte."""

    item_format: str
    data: bytes

    def __len__(self) -> int:
        return len(self.data) // struct.calcsize(self.item_format)

    @property
    def values(self) -> tuple:
        return struct.unpack(f"<{len(self)}{self.item_format}", self.data)


@dataclass(frozen=True)
class ListItem:
    item_id: int
    class_name: str
    value: Any


@dataclass(frozen=True)
class SparseList:
    """Liste indexée. ``next_id`` est un compteur d'identifiants, pas une longueur."""

    next_id: int
    items: tuple[ListItem, ...]


@dataclass(frozen=True)
class TypedArray:
    class_name: str
    items: tuple[Any, ...]


class BinaryReader:
    """Curseur borné : toute lecture hors limites lève une erreur explicite."""

    def __init__(self, data: bytes) -> None:
        self._data = data
        self.position = 0

    @property
    def at_end(self) -> bool:
        return self.position == len(self._data)

    def take(self, size: int) -> bytes:
        end = self.position + size
        if size < 0 or end > len(self._data):
            raise AsdFormatError(f"lecture de {size} octets impossible à l'offset {self.position}")
        chunk = self._data[self.position : end]
        self.position = end
        return chunk

    def expect(self, expected: bytes, label: str) -> None:
        offset = self.position
        if self.take(len(expected)) != expected:
            raise AsdFormatError(f"{label} absente à l'offset {offset}")

    def scalar(self, fmt: str) -> Any:
        return struct.unpack(fmt, self.take(struct.calcsize(fmt)))[0]

    def boolean(self) -> bool:
        byte = self.scalar("<B")
        if byte > 1:
            raise AsdFormatError(f"booléen invalide ({byte}) à l'offset {self.position - 1}")
        return bool(byte)

    def name(self) -> str:
        return self.take(self.scalar("<B")).decode("ascii")

    def text(self) -> str:
        return self.take(2 * self.scalar("<i")).decode("utf-16-le")

    def packed_array(self, item_format: str) -> PackedArray:
        return PackedArray(item_format, self.take(self.scalar("<i") * struct.calcsize(item_format)))

    def type_ref(self) -> TypeRef:
        code = self.scalar("<B")
        return TypeRef(code, self.name()) if code == OBJECT_CODE else TypeRef(code)


class BinaryWriter:
    """Pendant exact de BinaryReader."""

    def __init__(self) -> None:
        self._buffer = bytearray()

    def getvalue(self) -> bytes:
        return bytes(self._buffer)

    def raw(self, chunk: bytes) -> None:
        self._buffer += chunk

    def scalar(self, fmt: str, value: Any) -> None:
        self._buffer += struct.pack(fmt, value)

    def boolean(self, value: bool) -> None:
        self.scalar("<B", int(value))

    def name(self, value: str) -> None:
        encoded = value.encode("ascii")
        self.scalar("<B", len(encoded))
        self.raw(encoded)

    def text(self, value: str) -> None:
        encoded = value.encode("utf-16-le")
        self.scalar("<i", len(encoded) // 2)
        self.raw(encoded)

    def packed_array(self, array: PackedArray) -> None:
        self.scalar("<i", len(array))
        self.raw(array.data)

    def type_ref(self, ref: TypeRef) -> None:
        self.scalar("<B", ref.code)
        if ref.code == OBJECT_CODE:
            self.name(ref.class_name)


class Schema:
    """Classes déclarées par le fichier, dans leur ordre d'origine."""

    def __init__(self, classes: Iterable[ClassDef]) -> None:
        self._classes = {definition.name: definition for definition in classes}

    def __getitem__(self, name: str) -> ClassDef:
        try:
            return self._classes[name]
        except KeyError:
            raise AsdFormatError(f"classe « {name} » absente du schéma") from None

    @classmethod
    def read(cls, reader: BinaryReader) -> Schema:
        return cls([cls._read_class(reader) for _ in range(reader.scalar("<i"))])

    @staticmethod
    def _read_class(reader: BinaryReader) -> ClassDef:
        name = reader.type_ref().class_name
        size = reader.scalar("<i")
        if size >= 0:
            return ClassDef(name, tuple((reader.text(), reader.type_ref()) for _ in range(size)))
        if size not in (SPARSE_LIST, TYPED_ARRAY):
            raise AsdFormatError(f"conteneur inconnu ({size}) pour la classe « {name} »")
        return ClassDef(name, container=size)

    def write(self, writer: BinaryWriter) -> None:
        writer.scalar("<i", len(self._classes))
        for definition in self._classes.values():
            writer.type_ref(TypeRef(OBJECT_CODE, definition.name))
            writer.scalar("<i", definition.container or len(definition.fields))
            for name, ref in definition.fields:
                writer.text(name)
                writer.type_ref(ref)


class ValueCodec:
    """Lit et écrit des valeurs en suivant un schéma."""

    def __init__(self, schema: Schema) -> None:
        self._schema = schema

    def read(self, reader: BinaryReader, ref: TypeRef) -> Any:
        if ref.code == OBJECT_CODE:
            return self._read_object(reader, self._schema[ref.class_name])
        if ref.code == BOOL_CODE:
            return reader.boolean()
        if ref.code == STRING_CODE:
            return reader.text()
        if ref.code in SCALAR_FORMATS:
            return reader.scalar(SCALAR_FORMATS[ref.code])
        if ref.code in ARRAY_FORMATS:
            return reader.packed_array(ARRAY_FORMATS[ref.code])
        raise AsdFormatError(f"type inconnu {ref.code:#04x} à l'offset {reader.position}")

    def write(self, writer: BinaryWriter, ref: TypeRef, value: Any) -> None:
        if ref.code == OBJECT_CODE:
            self._write_object(writer, self._schema[ref.class_name], value)
        elif ref.code == BOOL_CODE:
            writer.boolean(value)
        elif ref.code == STRING_CODE:
            writer.text(value)
        elif ref.code in SCALAR_FORMATS:
            writer.scalar(SCALAR_FORMATS[ref.code], value)
        else:
            writer.packed_array(value)

    def _read_object(self, reader: BinaryReader, definition: ClassDef) -> Any:
        if definition.container == SPARSE_LIST:
            return self._read_list(reader)
        if definition.container == TYPED_ARRAY:
            return self._read_array(reader)
        return {name: self.read(reader, ref) for name, ref in definition.fields}

    def _write_object(self, writer: BinaryWriter, definition: ClassDef, value: Any) -> None:
        if definition.container == SPARSE_LIST:
            self._write_list(writer, value)
        elif definition.container == TYPED_ARRAY:
            self._write_array(writer, value)
        else:
            for name, ref in definition.fields:
                self.write(writer, ref, value[name])

    def _read_list(self, reader: BinaryReader) -> SparseList:
        next_id = reader.scalar("<i")
        items = []
        while (ref := reader.type_ref()) != NULL_REF:
            item_id = reader.scalar("<i")
            items.append(ListItem(item_id, ref.class_name, self.read(reader, ref)))
        return SparseList(next_id, tuple(items))

    def _write_list(self, writer: BinaryWriter, value: SparseList) -> None:
        writer.scalar("<i", value.next_id)
        for item in value.items:
            ref = TypeRef(OBJECT_CODE, item.class_name)
            writer.type_ref(ref)
            writer.scalar("<i", item.item_id)
            self.write(writer, ref, item.value)
        writer.type_ref(NULL_REF)

    def _read_array(self, reader: BinaryReader) -> TypedArray:
        size = reader.scalar("<i")
        ref = reader.type_ref()
        return TypedArray(ref.class_name, tuple(self.read(reader, ref) for _ in range(size)))

    def _write_array(self, writer: BinaryWriter, value: TypedArray) -> None:
        ref = TypeRef(OBJECT_CODE, value.class_name)
        writer.scalar("<i", len(value.items))
        writer.type_ref(ref)
        for item in value.items:
            self.write(writer, ref, item)
