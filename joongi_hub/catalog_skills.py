"""Read-only, namespaced skill roots with consistent catalog selection."""

import copy
from pathlib import Path
from urllib.parse import urlparse

from joongi_hub.errors import RpcError
from joongi_hub.skills import Skills


class CatalogSkills:
    def __init__(self, base, preferences):
        self.base = base
        self.preferences = preferences
        self.directory = base.directory

    def _items(self, selection, warnings=None):
        result = self.base.source_items(warnings)
        for source in selection.value["sources"]:
            directory = Path(source["path"])
            if not directory.is_dir():
                if warnings is not None and source["enabled"]:
                    warnings.append(
                        f"{source['id']} 출처 폴더를 찾을 수 없습니다. 경로를 확인하세요."
                    )
                continue
            skills = Skills(directory)
            for item in skills.list(warnings):
                identity = source["id"] + "__" + item["name"]
                if identity in result:
                    if warnings is not None:
                        warnings.append(
                            f"{identity} 이름이 겹쳐 공용 스킬을 유지했습니다. 출처 ID를 바꾸세요."
                        )
                    continue
                result[identity] = (
                    skills,
                    item["name"],
                    source["id"],
                    {
                        **item,
                        "name": identity,
                        "source": source["id"],
                        "source_name": source["name"],
                        "uri": Skills.uri(identity, item["name"] + "/SKILL.md"),
                    },
                )
        return result

    def _classified(self, warnings):
        selection = self.preferences.snapshot()
        for name, (reader, original, source, item) in self._items(selection, warnings).items():
            categories = selection.categories(
                "skill", name, source=source, inherited=item.get("categories")
            )
            yield (
                name,
                (
                    reader,
                    original,
                    source,
                    {
                        **item,
                        "source": source,
                        "categories": categories,
                        "search_enabled": selection.allows(
                            "skill", name, source=source, categories=categories
                        ),
                    },
                ),
            )

    def source_items(self, warnings=None):
        return {
            name: entry for name, entry in self._classified(warnings) if entry[3]["search_enabled"]
        }

    def inventory(self, warnings=None):
        return [entry[3] for _, entry in sorted(self._classified(warnings))]

    def list(self):
        return [item for item in self.inventory() if item["search_enabled"]]

    def _source(self, name):
        item = self.source_items().get(name)
        if item is None:
            raise RpcError(-32602, "Unknown or disabled skill in this catalog")
        return item[0], item[1]

    @staticmethod
    def _rewrite(value, original, identity):
        result = copy.deepcopy(value)
        if original == identity:
            return result
        if isinstance(result, dict):
            for key, item in list(result.items()):
                if (
                    key == "uri"
                    and isinstance(item, str)
                    and item.startswith(Skills.uri(original, ""))
                ):
                    result[key] = (
                        Skills.uri(identity, original + "/") + item[len(Skills.uri(original, "")) :]
                    )
                elif key in {"resources", "resource", "files"}:
                    result[key] = CatalogSkills._rewrite(item, original, identity)
        elif isinstance(result, list):
            result = [CatalogSkills._rewrite(item, original, identity) for item in result]
        return result

    def read_bytes(self, name, path="SKILL.md"):
        source, original = self._source(name)
        return source.read_bytes(original, path)

    def read(self, name, path="SKILL.md"):
        source, original = self._source(name)
        value = self._rewrite(source.read(original, path), original, name)
        value["name"] = name
        return value

    def _uri_source(self, uri):
        parsed = urlparse(uri)
        source, original = self._source(parsed.netloc)
        if parsed.netloc == original:
            return source, original, uri, parsed.netloc
        prefix = Skills.uri(parsed.netloc, original + "/")
        if not uri.startswith(prefix):
            raise RpcError(-32602, "Invalid namespaced skill URI")
        return source, original, Skills.uri(original, "") + uri[len(prefix) :], parsed.netloc

    def read_uri(self, uri):
        source, original, original_uri, identity = self._uri_source(uri)
        value = self._rewrite(source.read_uri(original_uri), original, identity)
        value["name"] = identity
        return value

    def read_directory(self, uri):
        source, original, original_uri, identity = self._uri_source(uri)
        return self._rewrite(source.read_directory(original_uri), original, identity)

    def entry(self, name):
        source, original = self._source(name)
        return self._rewrite(source.entry(original), original, name)

    def entries(self):
        entries = []
        for name, (source, original, _, _) in sorted(self.source_items().items()):
            try:
                entries.append(self._rewrite(source.entry(original), original, name))
            except (RpcError, OSError, ValueError, RuntimeError):
                # A source may disappear between discovery and reading the manifest.
                continue
        return entries
