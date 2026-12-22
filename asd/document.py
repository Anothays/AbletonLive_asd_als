"""Lecture et écriture sûres d'un fichier .asd complet."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .codec import AsdFormatError, BinaryReader, BinaryWriter, PackedArray, Schema, TypeRef, ValueCodec

FILE_SIGNATURE = b"\x06\x49"
CONTAINER_SIGNATURE = bytes.fromhex("AB1E5678")
RESERVED_SIZE = 12


@dataclass
class Header:
    """Partie propre au .asd, placée avant le conteneur.

    ``reserved`` et ``padding`` sont constants dans tous les fichiers observés ;
    leur rôle est inconnu, ils sont donc recopiés tels quels.
    """

    cut_points: PackedArray
    reserved: bytes
    padding: bytes
    has_clip_settings: bool

    @classmethod
    def read(cls, reader: BinaryReader) -> Header:
        reader.expect(FILE_SIGNATURE, "signature .asd")
        return cls(
            cut_points=reader.packed_array("I"),
            reserved=reader.take(RESERVED_SIZE),
            padding=reader.take(reader.scalar("<i")),
            has_clip_settings=reader.boolean(),
        )

    def write(self, writer: BinaryWriter) -> None:
        writer.raw(FILE_SIGNATURE)
        writer.packed_array(self.cut_points)
        writer.raw(self.reserved)
        writer.scalar("<i", len(self.padding))
        writer.raw(self.padding)
        writer.boolean(self.has_clip_settings)


@dataclass
class AsdFile:
    header: Header
    version: tuple[int, int]
    root_ref: TypeRef
    schema: Schema
    root: dict[str, Any]

    @classmethod
    def load(cls, path: Path) -> AsdFile:
        return cls.from_bytes(Path(path).read_bytes())

    @classmethod
    def from_bytes(cls, data: bytes) -> AsdFile:
        """Décode le fichier et refuse tout contenu qui ne serait pas réécrit à l'identique."""
        reader = BinaryReader(data)
        header = Header.read(reader)
        reader.expect(CONTAINER_SIGNATURE, "signature du conteneur")
        version = (reader.scalar("<B"), reader.scalar("<i"))
        root_ref = reader.type_ref()
        schema = Schema.read(reader)
        root = ValueCodec(schema).read(reader, root_ref)
        if not reader.at_end:
            raise AsdFormatError(f"données inattendues après l'offset {reader.position}")
        document = cls(header, version, root_ref, schema, root)
        if document.to_bytes() != data:
            raise AsdFormatError("réécriture non identique : variante de format non prise en charge")
        return document

    def to_bytes(self) -> bytes:
        writer = BinaryWriter()
        self.header.write(writer)
        writer.raw(CONTAINER_SIGNATURE)
        writer.scalar("<B", self.version[0])
        writer.scalar("<i", self.version[1])
        writer.type_ref(self.root_ref)
        self.schema.write(writer)
        ValueCodec(self.schema).write(writer, self.root_ref, self.root)
        return writer.getvalue()

    def save(self, path: Path) -> None:
        """Contrôle le résultat, puis remplace la cible de façon atomique."""
        target = Path(path)
        payload = self.to_bytes()
        AsdFile.from_bytes(payload)
        temporary = target.with_name(f"{target.name}.tmp")
        try:
            temporary.write_bytes(payload)
            os.replace(temporary, target)
        finally:
            temporary.unlink(missing_ok=True)
