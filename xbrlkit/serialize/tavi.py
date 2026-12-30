"""Project a neutral ``XbrlModel`` into a Project Tavi compiled model.

Tavi (XBRL International, PWD 2026-09-01 — previously "OIM Taxonomy") replaces
the XML taxonomy + instance pair with one JSON object model: taxonomy objects
and report objects live in a single document, and every object is a named,
QName-addressed, referenceable thing.

This is the third projection off the one parse (see :mod:`..model`): the holon
emits RDF, ``graph`` emits the LPG/parquet shape, and this emits Tavi. Nothing
upstream changes — the ``XbrlModel`` already carries what Tavi needs, because
Tavi's fact model (``factDimensions``: concept/period/unit/entity plus taxonomy
dimensions as peers) is the same shape the parse has always produced.

We emit a **compiled model** (``documentType`` ``…/compiled``): fully resolved,
no imports, self-contained — one file per filing, so a consumer needs nothing
else to read it.

The one genuine transformation is dimensionality. XBRL says it with arcroles
over ``<xs:element>``s — a hypercube is an element, an axis is an element, a
domain and its members are elements — while Tavi gives each its own object
type. :func:`_dimensional` reads the definition networks back into cube,
dimension, domain class, domain network and member objects, which is also why
those elements must then be kept *out* of ``concepts``: in Tavi they are no
longer concepts, and emitting them twice would collide on the name.

**Whatever Tavi has nowhere to put** is not hidden: :func:`to_tavi_report`
returns a :class:`GapReport` alongside the document, split into what the model
cannot express and what this emitter has not mapped yet, so neither is blamed
for the other. That report is the substantive output of the exercise.

Written against the prose of PWD-2026-09-01 and checked against the eight
example models published with the draft's demo. There is still no
``tavi-schema.json`` to validate against, so :data:`SPEC_AMBIGUITIES` records
where the draft is unclear or contradicts itself and what this emitter chose.

It was then diffed, object class by object class, against the compiled model
Arelle's ``XbrlModel`` plugin (Arelle PR #2418, unreleased) writes for the same
filing — the same exercise the OIM projection ran against ``saveLoadableOIM``.
Where the two disagreed and the draft decided it, this emitter was fixed
(period literals, the entity SQName, fact language, the pure and shares
datatypes, root sources, nillable, hypercube headings); where the draft did not
decide it, the disagreement is recorded below as an ambiguity.
"""

from __future__ import annotations

import re

import json
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date
from itertools import count

from ..model import Arc, Concept, FactProvenance, Network, Period, XbrlFact, XbrlModel
from ..namespaces import HOLON_VOCAB, PROV_VOCAB, TAVI_REPORT_BASE
from ._values import (
  entity_prefix,
  entity_sqname,
  language_tag,
  period_interval,
)

TAVI_VERSION = "PWD-2026-09-01"
TAVI_BASE = "https://xbrl.org/PWD/2026-09-01"
DOCTYPE_COMPILED = f"{TAVI_BASE}/compiled"

# Reserved prefixes, per section 2.4. `xs` is bound to the http form used by
# every namespaces-map example in the draft, not the https form in the section
# 2.4 table — see SPEC_AMBIGUITIES.
RESERVED_NAMESPACES: dict[str, str] = {
  "xbrl": TAVI_BASE,
  "xbrlr": f"{TAVI_BASE}/report",
  "xbrla": f"{TAVI_BASE}/accounting",
  "xs": "http://www.w3.org/2001/XMLSchema",
  "iso4217": "http://www.xbrl.org/2003/iso4217",
  "utr": f"{TAVI_BASE}/utr",
}

# Namespace for the objects this emitter mints (facts, groups, the model
# object). Report-scoped so two filings never collide. See namespaces.py.
REPORT_NS_BASE = TAVI_REPORT_BASE
REPORT_PREFIX = "rpt"

# XBRL 2.1 item type -> Tavi datatype QName. Every target here was verified
# against the built-in model in Appendix E; an unverified item type is recorded
# as a gap rather than guessed, because a wrong datatype is a silent
# correctness bug that a validator would not catch.
ITEM_TYPE_DATATYPES: dict[str, str] = {
  "monetaryItemType": "xbrlr:monetary",
  # xbrlr:pure is the *unit* (Appendix E); the datatype it measures is pureType.
  "pureItemType": "xbrlr:pureType",
  # No core datatype types a share count. The accounting module the draft
  # reserves the xbrla prefix for defines one, per the copy Arelle ships — see
  # SPEC_AMBIGUITIES: shares-datatype-in-unpublished-module.
  "sharesItemType": "xbrla:sharesType",
  "percentItemType": "xbrlr:percent",
  "perShareItemType": "xbrlr:perShare",
  "textBlockItemType": "xbrlr:textBlock",
  "areaItemType": "xbrlr:area",
  "energyItemType": "xbrlr:energy",
  "flowItemType": "xbrlr:flow",
  "forceItemType": "xbrlr:force",
  "frequencyItemType": "xbrlr:frequency",
  "lengthItemType": "xbrlr:length",
  "massItemType": "xbrlr:mass",
  "memoryItemType": "xbrlr:memory",
  "planeAngleItemType": "xbrlr:planeAngle",
  "powerItemType": "xbrlr:power",
  "pressureItemType": "xbrlr:pressure",
  "speedItemType": "xbrlr:speed",
  "temperatureItemType": "xbrlr:temperature",
  "voltageItemType": "xbrlr:voltage",
  "volumeItemType": "xbrlr:volume",
  "durationItemType": "xbrlr:duration",
  "dateTimeItemType": "xbrlr:dateTime",
  "stringItemType": "xs:string",
  "normalizedStringItemType": "xs:normalizedString",
  "booleanItemType": "xs:boolean",
  "dateItemType": "xs:date",
  "gYearItemType": "xs:gYear",
  "anyURIItemType": "xs:anyURI",
  "integerItemType": "xs:integer",
  "decimalItemType": "xs:decimal",
  "QNameItemType": "xs:QName",
  # Extensible enumerations have a built-in datatype; the domain a concept
  # restricts its values to (enum2:domain) is not in the model yet.
  "enumerationItemType": "xbrlr:enumeration",
  "enumerationSetItemType": "xbrlr:enumeration",
}

# Item types with no built-in Tavi datatype at all — a gap in the model, not in
# this emitter. Kept separate so the gap report does not blame the spec for our
# own unmapped types. Empty since the share count moved to the accounting module.
ITEM_TYPES_WITHOUT_BUILTIN: frozenset[str] = frozenset()

# XML Schema simple types a custom datatype object may name as its baseType.
# Anything Arelle reports outside this set (anyType, the xbrli unions) falls
# back to xs:string, the base every text-derived item type shares.
XSD_SIMPLE_TYPES: frozenset[str] = frozenset(
  {
    "string", "boolean", "decimal", "float", "double", "duration", "dateTime",
    "time", "date", "gYearMonth", "gYear", "gMonthDay", "gDay", "gMonth",
    "hexBinary", "base64Binary", "anyURI", "QName", "NOTATION",
    "normalizedString", "token", "language", "NMTOKEN", "NMTOKENS", "Name",
    "NCName", "ID", "IDREF", "IDREFS", "ENTITY", "ENTITIES", "integer",
    "nonPositiveInteger", "negativeInteger", "long", "int", "short", "byte",
    "nonNegativeInteger", "unsignedLong", "unsignedInt", "unsignedShort",
    "unsignedByte", "positiveInteger", "yearMonthDuration", "dayTimeDuration",
    "dateTimeStamp",
  }
)  # fmt: skip

# Label role URI -> Tavi label type QName. Section 14.6 keeps the XBRL 2.1 and
# Link Role Registry roles and addresses them by QName instead of URI; this map
# is transcribed from the core model's own labelTypes, using the *prose* URIs
# for the two entries where the core model contradicts itself (see
# SPEC_AMBIGUITIES: duplicate-label-uris).
LABEL_ROLE_TYPES: dict[str, str] = {
  "http://www.xbrl.org/2003/role/label": "xbrl:label",
  "http://www.xbrl.org/2003/role/terseLabel": "xbrl:terseLabel",
  "http://www.xbrl.org/2003/role/verboseLabel": "xbrl:verboseLabel",
  "http://www.xbrl.org/2003/role/totalLabel": "xbrl:totalLabel",
  "http://www.xbrl.org/2003/role/periodStartLabel": "xbrl:periodStartLabel",
  "http://www.xbrl.org/2003/role/periodEndLabel": "xbrl:periodEndLabel",
  "http://www.xbrl.org/2003/role/documentation": "xbrl:documentation",
  "http://www.xbrl.org/2003/role/negativeLabel": "xbrl:negativeLabel",
  "http://www.xbrl.org/2003/role/negativeTerseLabel": "xbrl:negativeTerseLabel",
  "http://www.xbrl.org/2003/role/negativeVerboseLabel": "xbrl:negativeVerboseLabel",
  "http://www.xbrl.org/2003/role/positiveLabel": "xbrl:positiveLabel",
  "http://www.xbrl.org/2003/role/positiveTerseLabel": "xbrl:positiveTerseLabel",
  "http://www.xbrl.org/2003/role/positiveVerboseLabel": "xbrl:positiveVerboseLabel",
  "http://www.xbrl.org/2003/role/zeroLabel": "xbrl:zeroLabel",
  "http://www.xbrl.org/2003/role/zeroTerseLabel": "xbrl:zeroTerseLabel",
  "http://www.xbrl.org/2003/role/zeroVerboseLabel": "xbrl:zeroVerboseLabel",
  "http://www.xbrl.org/2006/role/restatedLabel": "xbrl:restatedLabel",
  "http://www.xbrl.org/2009/role/negatedLabel": "xbrl:negatedLabel",
  "http://www.xbrl.org/2009/role/negatedTerseLabel": "xbrl:negatedTerseLabel",
  "http://www.xbrl.org/2009/role/negatedTotalLabel": "xbrl:negatedTotalLabel",
  "http://www.xbrl.org/2009/role/negatedNetLabel": "xbrl:negatedNetLabel",
  "http://www.xbrl.org/2009/role/negatedPeriodEndLabel": "xbrl:negatedPeriodEndLabel",
  "http://www.xbrl.org/2009/role/negatedPeriodStartLabel": "xbrl:negatedPeriodStartLabel",
  "http://www.xbrl.org/2009/role/netLabel": "xbrl:netLabel",
  "http://www.xbrl.org/2009/role/deprecatedLabel": "xbrl:deprecatedLabel",
  "http://www.xbrl.org/2009/role/deprecatedDateLabel": "xbrl:deprecatedDateLabel",
  "http://www.xbrl.org/2009/role/negativePeriodEndLabel": "xbrl:negativePeriodEndLabel",
  "http://www.xbrl.org/2009/role/negativePeriodEndTotalLabel": (
    "xbrl:negativePeriodEndTotalLabel"
  ),
  "http://www.xbrl.org/2009/role/negativePeriodStartLabel": (
    "xbrl:negativePeriodStartLabel"
  ),
  "http://www.xbrl.org/2009/role/negativePeriodStartTotalLabel": (
    "xbrl:negativePeriodStartTotalLabel"
  ),
  "http://www.xbrl.org/2009/role/positivePeriodEndLabel": "xbrl:positivePeriodEndLabel",
  "http://www.xbrl.org/2009/role/positivePeriodEndTotalLabel": (
    "xbrl:positivePeriodEndTotalLabel"
  ),
  "http://www.xbrl.org/2009/role/positivePeriodStartLabel": (
    "xbrl:positivePeriodStartLabel"
  ),
  "http://www.xbrl.org/2009/role/positivePeriodStartTotalLabel": (
    "xbrl:positivePeriodStartTotalLabel"
  ),
  "http://xbrl.us/us-gaap/role/label/negated": "xbrl:negated",
  "http://xbrl.us/us-gaap/role/label/negatedPeriodEnd": "xbrl:negatedPeriodEnd",
  "http://xbrl.us/us-gaap/role/label/negatedPeriodStart": "xbrl:negatedPeriodStart",
  "http://xbrl.us/us-gaap/role/label/negatedTotal": "xbrl:negatedTotal",
}
DEFAULT_LABEL_TYPE = "xbrl:label"
DOCUMENTATION_LABEL_TYPE = "xbrl:documentation"

PRESENTATION_RELATIONSHIP = "xbrl:parent-child"
CALCULATION_RELATIONSHIP = "xbrl:summation-item"
# Section 10.4: the virtual origin a network root is anchored to. Not rendered;
# it exists so several roots can be declared and ordered.
ROOT_SOURCE = "xbrl:rootSource"

# Points where PWD-2026-09-01 is unclear or contradicts itself, and the reading
# this emitter took. Carried in the output so a reviewer sees the assumptions
# rather than having to infer them from the bytes.
SPEC_AMBIGUITIES: tuple[dict[str, str], ...] = (
  {
    "id": "xs-namespace-scheme",
    "where": "section 2.4 reserved prefixes vs. every namespaces-map example",
    "issue": (
      "The reserved-prefix table binds xs to https://www.w3.org/2001/XMLSchema; "
      "all six namespaces-map examples and the built-in model bind it to the "
      "http form. Section 4.2.2 requires a reserved alias to carry exactly its "
      "prescribed URI (oimce:invalidURIForReservedAlias), so the examples are "
      "invalid against the table. Arelle's XbrlModel plugin has the same split: "
      "https in its reserved-prefix constants, http in every resource it ships "
      "and in the documents it writes."
    ),
    "choice": "http form — it is XML Schema's real namespace and the examples agree.",
  },
  {
    "id": "shares-datatype-in-unpublished-module",
    "where": "built-in datatypes (Appendix E) vs. section 2.4's xbrla prefix",
    "issue": (
      "No core datatype types a share count, which every equity filing reports; "
      "xbrlr:perShare exists but nothing it divides by. Section 2.4 reserves "
      "xbrla for an accounting module and an example imports "
      "../spec-taxonomies/xbrla.json; section 15 publishes part of that module "
      "in prose and no machine-readable copy is published. The copy in "
      "Arelle's XbrlModel plugin (pull request 2418) defines xbrla:sharesType, "
      "a unit xbrla:shares, and xbrla:MonetaryPerShare. Beside it: section 7 "
      "says a built-in model must not appear in an import mapping, and the "
      "section 4.2.3 example maps xbrla to a file."
    ),
    "choice": (
      "sharesItemType maps to xbrla:sharesType and the shares unit to "
      "xbrla:shares, on the strength of the reference implementation's copy; "
      "perShareItemType keeps the built-in xbrlr:perShare."
    ),
  },
  {
    "id": "xbrlr-decimal-undefined",
    "where": "section 8.2.1 unit object examples",
    "issue": (
      "The unit examples use dataType xbrlr:decimal, which is not defined in "
      "the built-in model and is not an XML Schema built-in, so those examples "
      "raise oimte:invalidQNameReference against the unit object's own "
      "constraint. Arelle's types module does not define it either."
    ),
    "choice": (
      "a unit's dataType is the datatype of what it measures — xbrlr:monetary "
      "for a currency, xbrla:sharesType for shares — and xs:decimal otherwise."
    ),
  },
  {
    "id": "duplicate-label-uris",
    "where": "core model label types (Appendix E)",
    "issue": (
      "Two URIs are each bound to two label types, which the model's own "
      "oimte:duplicateLabelURI forbids: "
      ".../2009/role/negativePeriodEndTotalLabel carries both "
      "xbrl:negativePeriodEndLabel and xbrl:negativePeriodEndTotalLabel, and "
      ".../2009/role/positivePeriodStartTotalLabel carries both "
      "xbrl:positivePeriodEndTotalLabel and xbrl:positivePeriodStartTotalLabel. "
      "The consequence is that .../negativePeriodEndLabel and "
      ".../positivePeriodEndTotalLabel have no binding at all, so a filing "
      "using either Link Role Registry role has nothing to map to. Appendix "
      "A.6's non-normative list gives each type its matching URI; the core "
      "model breaks the draft's own section 11.8.2 rule. The core.json Arelle "
      "ships carries the same two duplicates."
    ),
    "choice": "the A.6 URIs are used, which restores a 1:1 role/type mapping.",
  },
  {
    "id": "domain-vs-domainNetwork",
    "where": "Appendix B vs. section 5.10.1",
    "issue": (
      "Appendix B names the cube dimension's domain property `domain`; section "
      "5.10.1, all twenty uses across the eight example models, and Arelle's "
      "converter name it `domainNetwork`."
    ),
    "choice": "domainNetwork.",
  },
  {
    "id": "reconciliation-required-but-unused",
    "where": "section 14.3.2 vs. Appendix E and the published example models",
    "issue": (
      "Section 14.3.2 requires xbrl:reconciliation on xbrl:summation-item "
      "relationships and defines it as whether a contributing concept is "
      "included in the reconciliation; Appendix E's summation-item type lists "
      "only xbrl:weight as required and documents reconciliation as an "
      "exemption marker. None of the eight example models carries it, though "
      "they use xbrl:weight on those same relationships 42 times. Which copy "
      "is the rule, and is it required?"
    ),
    "choice": (
      "not emitted: an XBRL 2.1 calculation arc carries no reconciliation flag, "
      "so there is nothing true to write."
    ),
  },
  {
    "id": "period-literal-form",
    "where": "section 8.5.2.2 vs. xbrlr:periodString (Appendix E) vs. the examples",
    "issue": (
      "Section 8.5.2.2 permits a date-only value and says how it resolves. "
      "The built-in xbrlr:periodString requires xs:dateTime values in canonical "
      "form, states that the time component cannot be omitted "
      "(oimce:invalidPeriodRepresentation), and is never bound to xbrl:period "
      "in the text; section 5.12.1 requires a canonical dateTime and its own "
      "example writes a bare date. The examples write twelve instants as bare "
      "dates and durations in both forms, so two forms are specified and "
      "nothing says which one a fact carries."
    ),
    "choice": (
      "the datatype's form — dateTime with an exclusive end, identical to "
      "xBRL-JSON and to Arelle's converter, so a fact's period literal is the "
      "same in both projections of one filing."
    ),
  },
  {
    "id": "language-case",
    "where": "section 5.6 (the domain class example) vs. xBRL-JSON's language rule",
    "issue": (
      "The domain class example writes fr-CA, which BCP 47 recommends. "
      "xBRL-JSON requires the lower-case form (xbrlje:invalidLanguageCodeCase) "
      "and the draft does not say whether language values are case-normalised; "
      "Arelle applies xBRL-JSON's rule to a Tavi fact, so its own converter "
      "flags its own en-US output. BCP 47 tags are case-insensitive, so either "
      "form names the same language."
    ),
    "choice": (
      "lower case on facts, as xBRL-JSON; label languages keep the filing's "
      "literal, as the examples' labels do."
    ),
  },
  {
    "id": "fact-value-literal-type",
    "where": "section 8.4.1 vs. the published example models",
    "issue": (
      "The fact value's `value` may be any type (section 8.4.1). The examples "
      "write numeric values both as JSON strings and as JSON numbers; "
      "permitted, but the equivalence and precision of a number written as a "
      "number are not defined. Arelle's converter writes strings."
    ),
    "choice": (
      "strings — the reported lexical value, which is also what xBRL-JSON "
      "mandates and what keeps a large or precise decimal exact."
    ),
  },
  {
    "id": "fact-value-name-required-vs-example",
    "where": "section 8.4.1 vs. the section 8.3.1 example",
    "issue": (
      "Section 8.4.1 marks the fact value object's `name` (required); the fact "
      "object example in 8.3.1 writes its fact value with no name, while the "
      "valueSources examples in 8.4.1 name theirs (`aapl:f-9_val`)."
    ),
    "choice": (
      "no name on the fact value — the 8.3.1 example's shape, which every "
      "reader of this document has accepted — until the editors say which "
      "is the rule."
    ),
  },
  {
    "id": "factLocation-allowed-objects",
    "where": "section 14.3.7 vs. the core model (Appendix E)",
    "issue": (
      "Section 14.3.7 defines xbrl:factLocation as a fact property whose value "
      "is the QName of a group object and gives it allowedObjects of "
      "xbrl:factObject; Appendix E's copy of the core model gives it "
      "allowedObjects of xbrl:groupObject. A group cannot carry its own "
      "location, so the appendix is the copy that is wrong. The property is "
      "also single-valued (section 11.6.2 forbids conflicting values), so a "
      "fact presented in two sections has no standard way to say so."
    ),
    "choice": (
      "written on fact objects as section 14.3.7 says, for every fact that "
      "belongs to exactly one section; a fact in more carries rs:groups, a "
      "QName set, instead."
    ),
  },
  {
    "id": "missing-domain-class",
    "where": "section 5.7.1, dimension object",
    "issue": (
      "Section 5.7.1 requires domainClass on a dimension object. An axis used "
      "only on a context has no declared domain, and a typed axis has no "
      "domain class either."
    ),
    "choice": "Omit domainClass when the axis has no declared domain.",
  },
  {
    "id": "domain-also-member",
    "where": "sections 5.6.2, 5.7.1 and 5.8.3 vs. XBRL Dimensions 1.0",
    "issue": (
      "XBRL Dimensions lets one element be the domain of one axis and a member "
      "of another. The draft gives every object a unique name "
      "(oimte:duplicateObjects), requires a dimension's domainClass and a "
      "domain network's root to be domain classes, and forbids a domain class "
      "as a relationship target (oimte:invalidDomainRelationshipTarget), so "
      "neither object type can stand for the element in both places."
    ),
    "choice": (
      "the element is a member, which is what a fact can report; the axis it is "
      "the domain of gets a domain class named by this emitter, with the "
      "element as that class's only child and in its rs:domainElement property."
    ),
  },
)


# The label roles the duplicate-label-uris ambiguity is about: the two the
# core model binds twice and the two it leaves unbound.
_DUPLICATE_LABEL_ROLES: frozenset[str] = frozenset(
  {
    "http://www.xbrl.org/2009/role/negativePeriodEndLabel",
    "http://www.xbrl.org/2009/role/negativePeriodEndTotalLabel",
    "http://www.xbrl.org/2009/role/positivePeriodEndTotalLabel",
    "http://www.xbrl.org/2009/role/positivePeriodStartTotalLabel",
  }
)


def _ambiguities_arising(model: XbrlModel, dimensional: Dimensional) -> dict[str, bool]:
  """Which SPEC_AMBIGUITIES this document forces a decision on.

  Most arise on every document by construction (a namespace is bound, a
  period literal is written). Label roles, language case, dimensions without
  a domain class and elements that are both domain and member depend on the
  filing. Entries absent here arise.
  """
  roles = {
    label.role
    for concept in model.concepts.values()
    for label in concept.labels
    if label.role
  }
  tags = [fact.language for fact in model.facts if fact.language]
  return {
    "duplicate-label-uris": bool(roles & _DUPLICATE_LABEL_ROLES),
    "language-case": any(tag != language_tag(tag) for tag in tags),
    "missing-domain-class": any(
      "domainClass" not in axis for axis in dimensional.dimensions
    ),
    "domain-also-member": bool(dimensional.stand_in_classes),
  }


@dataclass
class GapReport:
  """What the filing carries that the Tavi model has nowhere to put.

  The substantive output of the exercise: each entry is a concrete thing a real
  SEC filing expresses and PWD-2026-09-01 cannot, discovered by emitting rather
  than by reading.
  """

  # Item types Tavi has no built-in datatype for. A finding against the model.
  item_types_without_builtin: dict[str, int] = field(default_factory=dict)
  # Item types this emitter has not mapped yet. A finding against us — most are
  # taxonomy-defined (dei:*) and belong in a taxonomy, not the built-in model.
  item_types_unmapped_here: dict[str, int] = field(default_factory=dict)
  # Item types with no built-in mapping that were carried as datatype objects
  # (name + baseType) so the concept keeps its real type. Not a gap: a record.
  custom_datatypes: dict[str, int] = field(default_factory=dict)
  unmapped_label_roles: dict[str, int] = field(default_factory=dict)
  dropped_period_semantics: list[dict[str, object]] = field(default_factory=list)
  facts_without_cube: int = 0
  dimensional_facts: int = 0
  # Producer fact ids that were not valid SQName local names as given, or that
  # repeated, and were adjusted to be written as the fact's name.
  renamed_facts: int = 0
  notes: list[str] = field(default_factory=list)
  # Which SPEC_AMBIGUITIES this document actually forced a decision on. Most
  # arise on every document by construction; the two that depend on what the
  # filing carries are computed, so the report never claims a decision it did
  # not make (see _ambiguities_arising).
  ambiguities_arising: dict[str, bool] = field(default_factory=dict)

  def to_dict(self) -> dict[str, object]:
    return {
      "spec_version": TAVI_VERSION,
      "against_the_model": {
        "item_types_without_builtin": dict(
          sorted(self.item_types_without_builtin.items())
        ),
        "dropped_period_semantics": self.dropped_period_semantics,
        "spec_ambiguities": [
          {**a, "arises": self.ambiguities_arising.get(a["id"], True)}
          for a in SPEC_AMBIGUITIES
        ],
      },
      "against_this_emitter": {
        "item_types_unmapped_here": dict(sorted(self.item_types_unmapped_here.items())),
        "custom_datatypes": dict(sorted(self.custom_datatypes.items())),
        "unmapped_label_roles": dict(sorted(self.unmapped_label_roles.items())),
        "facts_without_cube": self.facts_without_cube,
        "dimensional_facts": self.dimensional_facts,
        "renamed_facts": self.renamed_facts,
      },
      "notes": self.notes,
    }


def to_tavi(
  model: XbrlModel, *, report_id: str | None = None, description: str | None = None
) -> str:
  """Project ``model`` into a Tavi compiled-model JSON string."""
  document, _ = to_tavi_report(model, report_id=report_id, description=description)
  return json.dumps(document, indent=2, sort_keys=False, default=str)


def to_tavi_report(
  model: XbrlModel, *, report_id: str | None = None, description: str | None = None
) -> tuple[dict[str, object], GapReport]:
  """Project ``model``, returning the document and what it could not express.

  ``report_id`` scopes the report's own namespace (the accession by default);
  ``description`` replaces the ``documentInfo`` sentence, which otherwise
  reads the model as an EDGAR filing.
  """
  report_id = report_id or model.filing.accession
  gaps = GapReport()
  namespaces = _namespaces(model, report_id)
  prefix_for_uri = {uri: prefix for prefix, uri in namespaces.items()}
  default_language = _default_language(model)

  dimensional = _dimensional(model)
  concepts, headings, datatypes = _concepts_and_headings(
    model, gaps, dimensional, prefix_for_uri
  )
  networks, groups, group_contents, group_labels = _networks_and_groups(
    model, dimensional, default_language
  )
  group_tree = _group_tree(model, groups)
  fact_groups = _fact_groups(model, groups)
  # A fact in one section carries the draft's own property; only a fact in
  # more needs rs:groups, and only then is the rs namespace bound for it.
  multi_section = any(len(names) > 1 for names in fact_groups.values())
  if multi_section:
    namespaces.setdefault("rs", HOLON_VOCAB)
  domain_element = _name_domain_elements(dimensional, namespaces)
  gaps.ambiguities_arising = _ambiguities_arising(model, dimensional)

  xbrl_model: dict[str, object] = {
    "name": f"{REPORT_PREFIX}:Report",
    "modelType": "xbrl:report",
    "properties": _model_properties(model),
    "propertyTypes": _property_types(
      model,
      sections=multi_section,
      domain_element=domain_element,
    ),
    "entities": _entities(model),
    "units": _units(model),
    "dataTypes": datatypes,
    "concepts": concepts,
    "headings": headings,
    "dimensions": dimensional.dimensions,
    "domainClasses": dimensional.domain_classes,
    "domainNetworks": dimensional.domain_networks,
    "members": dimensional.members,
    "cubes": dimensional.cubes,
    "labels": _labels(model, gaps, default_language)
    + _entity_labels(model, default_language)
    + group_labels,
    "networks": networks,
    "groups": groups,
    "groupContents": group_contents,
    "groupTree": group_tree,
  }
  xbrl_model["facts"] = _facts(
    model, gaps, dimensional, fact_groups, taken=_object_names(xbrl_model)
  )
  if group_tree is None:
    del xbrl_model["groupTree"]

  document: dict[str, object] = {
    "documentInfo": {
      "documentType": DOCTYPE_COMPILED,
      "namespaces": namespaces,
      "description": description
      or (
        f"{model.filing.form or 'filing'} {model.filing.accession} "
        f"(CIK {model.filing.cik}) projected from XBRL by xbrlkit"
      ),
    },
    "xbrlModel": {k: v for k, v in xbrl_model.items() if v},
  }
  return document, gaps


def _object_names(xbrl_model: dict[str, object]) -> set[str]:
  """Every name in the model so far (section 3.3: a name is given once)."""
  names = {str(xbrl_model["name"])}
  for value in xbrl_model.values():
    for obj in value if isinstance(value, list) else [value]:
      if isinstance(obj, dict) and "name" in obj:
        names.add(str(obj["name"]))
  return names


def _name_domain_elements(
  dimensional: Dimensional, namespaces: dict[str, str]
) -> str | None:
  """Write on each stand-in class the element it stands in for, and return the
  property's name, or ``None`` when there is no such class.

  A filing can use the ``rs`` prefix for a namespace of its own, so the
  property takes the prefix the vocabulary is bound to, or the next free one.
  """
  if not dimensional.stand_in_classes:
    return None
  prefix = next((p for p, uri in namespaces.items() if uri == HOLON_VOCAB), None)
  if prefix is None:
    free = (f"rs{n or ''}" for n in count())
    prefix = next(p for p in free if p not in namespaces)
    namespaces[prefix] = HOLON_VOCAB
  property_name = f"{prefix}:{DOMAIN_ELEMENT_PROPERTY.partition(':')[2]}"
  for domain in dimensional.domain_classes:
    element = dimensional.stand_in_classes.get(str(domain["name"]))
    if element is not None:
      domain["properties"] = [{"property": property_name, "value": element}]
  return property_name


@dataclass
class Dimensional:
  """The cube half of the model, rebuilt from the definition networks.

  XBRL expresses dimensionality as arcroles over ``<xs:element>``s: a hypercube
  is an element, an axis is an element, a domain and its members are elements.
  Tavi makes each a distinct object type, so this pass reads the arcroles and
  hands back the objects — plus ``claimed``, the element qnames that are now
  dimensional objects and must not also be emitted as concepts.
  """

  cubes: list[dict[str, object]] = field(default_factory=list)
  dimensions: list[dict[str, object]] = field(default_factory=list)
  domain_classes: list[dict[str, object]] = field(default_factory=list)
  domain_networks: list[dict[str, object]] = field(default_factory=list)
  members: list[dict[str, object]] = field(default_factory=list)
  claimed: set[str] = field(default_factory=set)
  # (all axes, required axes) per positive cube, for the section 8.5.2.5 check.
  cube_spaces: list[tuple[frozenset[str], frozenset[str]]] = field(default_factory=list)
  # cube name -> the extended link role whose definition linkbase declared its
  # hypercube, so the cube can join that role's group (section 10.2).
  cube_roles: dict[str, str] = field(default_factory=dict)
  # domain class named by this emitter -> the element it stands in for, which
  # is a member (SPEC_AMBIGUITIES: domain-also-member).
  stand_in_classes: dict[str, str] = field(default_factory=dict)

  def covers(self, signature: frozenset[str]) -> bool:
    """Whether some positive cube admits a fact carrying exactly ``signature``.

    A fact falls inside a cube when it uses no axis the cube lacks and supplies
    every axis the cube requires. Optional axes are the ones a fact may omit —
    see :func:`_cube_dimensions` for why a defaulted axis is optional.
    """
    return any(
      signature <= every and required <= signature
      for every, required in self.cube_spaces
    )


# XBRL Dimensions 1.0 arcroles. These are what ``Arc.arcrole`` preserves on a
# definition network, and they are the whole input to the cube reconstruction.
DIM_ALL = "http://xbrl.org/int/dim/arcrole/all"
DIM_NOT_ALL = "http://xbrl.org/int/dim/arcrole/notAll"
DIM_HYPERCUBE_DIMENSION = "http://xbrl.org/int/dim/arcrole/hypercube-dimension"
DIM_DIMENSION_DOMAIN = "http://xbrl.org/int/dim/arcrole/dimension-domain"
DIM_DOMAIN_MEMBER = "http://xbrl.org/int/dim/arcrole/domain-member"
DIM_DIMENSION_DEFAULT = "http://xbrl.org/int/dim/arcrole/dimension-default"

# Core dimensions are declared optional on every reconstructed cube: an XBRL
# hypercube constrains taxonomy dimensions only, and section 5.10.1's `optional`
# is what lets facts that omit a core dimension still fall inside the cube.
OPTIONAL_CORE_DIMENSIONS = ("xbrl:period", "xbrl:entity", "xbrl:unit", "xbrl:language")


def _report_namespace(report_id: str) -> str:
  return f"{REPORT_NS_BASE}/{report_id}"


def _dimensional(model: XbrlModel) -> Dimensional:
  """Rebuild cubes, dimensions, domains and members from definition networks.

  The traversal is XBRL Dimensions 1.0's, per base set: a hypercube's axes are
  the ``hypercube-dimension`` arcs in the role its ``all`` arc names, an
  axis's domain is the ``dimension-domain`` arc in *that* role, and so on down
  the members — each hop continuing in the previous arc's ``targetRole`` where
  one is set. A filing reuses one hypercube element across many sections with
  different axes and members, so cubes are one per (role, hypercube) and
  domain networks one per (cube, axis). Keying either on the element's QName
  alone, as this pass once did, unions every section into every cube — which
  the diff against Arelle's converter showed as cubes with axes and members
  their sections never declared.
  """
  out = Dimensional()
  # arcs by (role, arcrole): the unit of XDT traversal is the base set.
  by_role: dict[str, dict[str, list[Arc]]] = {}
  roles_in_order: list[str] = []
  for network in model.networks:
    if network.kind != "definition":
      continue
    if network.role_uri not in by_role:
      roles_in_order.append(network.role_uri)
    bucket = by_role.setdefault(network.role_uri, {})
    for arc in network.arcs:
      bucket.setdefault(arc.arcrole or "", []).append(arc)

  def arcs_from(role: str, arcrole: str, source: str) -> list[Arc]:
    return [a for a in by_role.get(role, {}).get(arcrole, []) if a.from_qname == source]

  # An axis with a default member is one a fact may omit: XBRL fills the gap
  # with the default, which is exactly what Tavi's `optional` cube dimension
  # means (section 5.10.1). Defaults are declared once, globally.
  defaults = {
    arc.from_qname: arc.to_qname
    for bucket in by_role.values()
    for arc in bucket.get(DIM_DIMENSION_DEFAULT, [])
  }
  defaulted_axes = frozenset(defaults)

  dimensions: dict[str, dict[str, object]] = {}
  domain_classes: dict[str, dict[str, object]] = {}
  member_domain_classes: dict[str, set[str]] = {}
  # Identical domain networks (same root, same edges) across sections share one
  # object; there is nothing to distinguish them by.
  domain_network_names: dict[tuple[str, tuple[tuple[str, str], ...]], str] = {}
  cube_count = 0

  for role in roles_in_order:
    seen_hypercubes: set[str] = set()
    for all_arc in by_role[role].get(DIM_ALL, []):
      hypercube = all_arc.to_qname
      if hypercube in seen_hypercubes:
        continue  # several primary items sharing one hypercube: one cube
      seen_hypercubes.add(hypercube)
      out.claimed.add(hypercube)
      hypercube_role = all_arc.target_role or role

      axes: list[str] = []
      cube_networks: dict[str, str] = {}
      for hd in arcs_from(hypercube_role, DIM_HYPERCUBE_DIMENSION, hypercube):
        axis = hd.to_qname
        if axis in axes:
          continue
        axes.append(axis)
        out.claimed.add(axis)
        axis_role = hd.target_role or hypercube_role
        domain_arcs = arcs_from(axis_role, DIM_DIMENSION_DOMAIN, axis)
        if not domain_arcs:
          # A typed dimension has no domain element; its values conform to a
          # datatype instead (section 5.7).
          dimensions.setdefault(axis, {"name": axis})
          continue
        domain = domain_arcs[0].to_qname
        out.claimed.add(domain)
        dimensions.setdefault(axis, {"name": axis, "domainClass": domain})
        domain_classes.setdefault(domain, {"name": domain})

        edges = _walk_domain(domain, domain_arcs[0].target_role or axis_role, arcs_from)
        for _, target in edges:
          out.claimed.add(target)
          member_domain_classes.setdefault(target, set()).add(domain)
        key = (domain, tuple(edges))
        network_name = domain_network_names.get(key)
        if network_name is None:
          network_name = f"{REPORT_PREFIX}:domain-{len(domain_network_names)}"
          domain_network_names[key] = network_name
          out.domain_networks.append(
            {
              "name": network_name,
              "root": domain,
              "relationships": [
                {"source": source, "target": target} for source, target in edges
              ],
            }
          )
        cube_networks[axis] = network_name

      cube_name = f"{REPORT_PREFIX}:cube-{cube_count}"
      cube_count += 1
      out.cube_roles[cube_name] = role
      out.cubes.append(
        {
          "name": cube_name,
          "cubeDimensions": _cube_dimensions(axes, cube_networks, defaulted_axes),
        }
      )
      out.cube_spaces.append((frozenset(axes), frozenset(axes) - defaulted_axes))

  # An axis outside every cube can declare its domain in several roles.
  # Keep the first domain on the axis and walk the members in each role.
  cube_axes = set(dimensions)
  for role, bucket in by_role.items():
    for arc in bucket.get(DIM_DIMENSION_DOMAIN, []):
      axis, domain = arc.from_qname, arc.to_qname
      if axis in cube_axes:
        continue
      dimensions.setdefault(axis, {"name": axis, "domainClass": domain})
      domain_classes[domain] = {"name": domain}
      out.claimed.update((axis, domain))
      for _, member in _walk_domain(domain, arc.target_role or role, arcs_from):
        out.claimed.add(member)
        member_domain_classes.setdefault(member, set()).add(domain)

  # A default belongs to its axis's domain even without a domain-member
  # arc. Only the cube walk creates domain networks.
  for axis, member in defaults.items():
    concept = model.concepts.get(member)
    if concept is not None and concept.is_undeclared:
      continue
    domain = dimensions.get(axis, {}).get("domainClass")
    if isinstance(domain, str) and member not in domain_classes:
      member_domain_classes.setdefault(member, set()).add(domain)
      out.claimed.add(member)

  # A fact's context can be the only use of an axis or member. Undeclared
  # members keep rs:undeclared and concepts with facts keep their datatype.
  # The context is the test, not ``is_domain_member``: a holon written before
  # #167 sets that on every primary item, line items and headers included.
  reported = {fact.concept_qname for fact in model.facts}
  on_context = {dim.member_qname for fact in model.facts for dim in fact.dims}
  for qname, concept in model.concepts.items():
    if qname in out.claimed or concept.is_undeclared:
      continue
    if concept.is_dimension_item:
      dimensions[qname] = {"name": qname}
    elif qname in on_context and qname not in reported:
      member_domain_classes[qname] = set()
    else:
      continue
    out.claimed.add(qname)

  # One element can be the domain of one axis and a member of another. It stays
  # a member and the axis gets a class of its own, so each name is written once.
  taken = (
    model.concepts.keys()
    | out.claimed
    | {_unit_qname(unit.measure) for unit in model.units}
    # A datatype in the report's namespace is written under the report prefix.
    | {
      f"{REPORT_PREFIX}:{concept.item_type.split(':', 1)[-1]}"
      for concept in model.concepts.values()
      if concept.item_type
    }
  )
  free_names = (
    name
    for index in count()
    if (name := f"{REPORT_PREFIX}:domain-class-{index}") not in taken
  )
  shared = sorted(domain_classes.keys() & member_domain_classes.keys())
  for qname, name in zip(shared, free_names):
    out.stand_in_classes[name] = qname
    del domain_classes[qname]
    # Section 5.6.1 requires allowedDomainItem.
    domain_classes[name] = {"name": name, "allowedDomainItem": "xbrl:memberObject"}
    member_domain_classes[qname].add(qname)
    for classes in member_domain_classes.values():
      if qname in classes:
        classes.remove(qname)
        classes.add(name)
    for dimension in dimensions.values():
      if dimension.get("domainClass") == qname:
        dimension["domainClass"] = name
    for domain_network in out.domain_networks:
      if domain_network["root"] == qname:
        domain_network["root"] = name
        domain_network["relationships"] = [
          {"source": name, "target": qname},
          *domain_network["relationships"],
        ]

  out.dimensions = [dimensions[axis] for axis in sorted(dimensions)]
  out.domain_classes = [domain_classes[d] for d in sorted(domain_classes)]
  for member in sorted(member_domain_classes):
    # Section 5.5.1: domainClasses is optional, but non-empty when present.
    obj: dict[str, object] = {"name": member}
    if classes := member_domain_classes[member]:
      obj["domainClasses"] = sorted(classes)
    out.members.append(obj)

  # Section 8.5.2.5 requires every fact to fall inside some positive cube, and
  # undimensioned facts fall inside none of the hypercubes above. An open cube
  # (section 14.5.3 — a cube with no cubeType) is the model's own idiom for
  # "any concept, no taxonomy dimensions".
  out.cubes.append(
    {
      "name": f"{REPORT_PREFIX}:cube-undimensioned",
      "cubeDimensions": _cube_dimensions([], {}, defaulted_axes),
    }
  )
  out.cube_spaces.append((frozenset(), frozenset()))
  return out


def _cube_dimensions(
  axes: list[str],
  domain_network_names: dict[str, str],
  defaulted_axes: frozenset[str],
) -> list[dict[str, object]]:
  """Cube dimensions: the concept dimension, the core three, then the axes.

  The concept dimension is left open (no ``domainNetwork``), which section
  14.5.3 defines as admitting every concept. Reconstructing a concept domain
  per hypercube from the primary-item side of the ``all`` arcs would narrow the
  cube without adding information a consumer of one filing can use.
  """
  dimensions: list[dict[str, object]] = [{"dimension": "xbrl:concept"}]
  dimensions.extend(
    {"dimension": core, "optional": True} for core in OPTIONAL_CORE_DIMENSIONS
  )
  for axis in axes:
    entry: dict[str, object] = {"dimension": axis}
    network = domain_network_names.get(axis)
    if network:
      entry["domainNetwork"] = network
    if axis in defaulted_axes:
      entry["optional"] = True
    dimensions.append(entry)
  return dimensions


def _walk_domain(
  root: str,
  role: str,
  arcs_from: Callable[[str, str, str], list[Arc]],
) -> list[tuple[str, str]]:
  """Flatten a domain-member tree into source/target pairs, cycle-safe.

  Each hop is looked up in the previous arc's ``targetRole`` where one is
  set, else in the role the walk is already in.
  """
  pairs: list[tuple[str, str]] = []
  seen: set[str] = {root}
  queue: list[tuple[str, str]] = [(root, role)]
  while queue:
    parent, current_role = queue.pop(0)
    for arc in arcs_from(current_role, DIM_DOMAIN_MEMBER, parent):
      pairs.append((parent, arc.to_qname))
      if arc.to_qname not in seen:
        seen.add(arc.to_qname)
        queue.append((arc.to_qname, arc.target_role or current_role))
  return pairs


def _namespaces(model: XbrlModel, report_id: str) -> dict[str, str]:
  """Prefix -> URI map: reserved prefixes, the filing's taxonomies, ours.

  Section 2.4: the URI is the authoritative identity and the prefix is a
  serialisation convenience, so a generated prefix is sufficient wherever the
  source namespace does not carry one.
  """
  namespaces = dict(RESERVED_NAMESPACES)
  namespaces[REPORT_PREFIX] = _report_namespace(report_id)
  # The entity scheme: the SQName ``cik:0000066740`` (or ``entity:<id>`` under
  # any other scheme) needs it bound.
  prefix, scheme = entity_prefix(model.entity)
  namespaces[prefix] = scheme
  # A fact's provenance is written under PROV-O and our own vocabulary; both
  # are bound only when a fact carries one, so a filing's document is unchanged.
  if any(fact.provenance is not None for fact in model.facts):
    namespaces["prov"] = PROV_VOCAB
    namespaces["rs"] = HOLON_VOCAB
  if _report_properties_used(model):
    namespaces["rs"] = HOLON_VOCAB

  by_uri = {uri: prefix for prefix, uri in namespaces.items()}
  for concept in model.concepts.values():
    _bind(namespaces, by_uri, concept.qname, concept.namespace)
    # An item type with no built-in equivalent becomes a datatype object named
    # by its own QName, so its namespace needs a prefix too.
    if concept.item_type_qname and concept.item_type_namespace:
      local = concept.item_type_qname.split(":", 1)[-1]
      if local not in ITEM_TYPE_DATATYPES:
        _bind(namespaces, by_uri, concept.item_type_qname, concept.item_type_namespace)
  return namespaces


def _bind(
  namespaces: dict[str, str], by_uri: dict[str, str], qname: str, uri: str
) -> None:
  """Bind ``uri`` under the prefix ``qname`` carries, or a generated one."""
  if not uri or uri in by_uri:
    return
  prefix = qname.split(":", 1)[0] if ":" in qname else None
  if not prefix or prefix in namespaces:
    prefix = f"ns{len(namespaces)}"
  namespaces[prefix] = uri
  by_uri[uri] = prefix


def _model_properties(model: XbrlModel) -> list[dict[str, object]]:
  """Model-level properties: the report's own dates (sections 14.3.5/14.3.6)."""
  properties: list[dict[str, object]] = []
  if model.filing.filing_date:
    properties.append(
      {
        "property": "xbrl:reportFilingDate",
        "value": model.filing.filing_date.isoformat(),
      }
    )
  if model.filing.reporting_style:
    properties.append(
      {"property": "rs:reportingStyle", "value": model.filing.reporting_style}
    )
  period_end = _stated_period_end(model)
  if period_end is not None:
    properties.append({"property": "rs:periodEndDate", "value": period_end.isoformat()})
  return properties


def _stated_period_end(model: XbrlModel) -> date | None:
  """The report's period end, when it needs a property of its own. A filing
  says it in a cover fact; a report with no cover page has nowhere else."""
  if any(f.concept_qname == PERIOD_END_FACT for f in model.facts):
    return None
  return model.filing.report_date


def _default_language(model: XbrlModel) -> str:
  """The language the filing reports its text in, for labels that have none.

  A label object requires a language (section 5.14.1) and an extended link
  role's definition carries none, so the group labels made from those
  definitions take the tag the filing's own text facts carry — ``en`` when
  the filing has no text facts at all.
  """
  tags = [fact.language for fact in model.facts if fact.language]
  if not tags:
    return "en"
  return max(set(tags), key=tags.count)


def _entities(model: XbrlModel) -> list[dict[str, object]]:
  """The reporting entity (section 8.1).

  An entity's SQName "includes the scheme and the identifier", so the scheme
  is the namespace and the identifier the local name — ``cik:0000066740`` for
  an SEC filer, the same name the OIM projection writes and Arelle's converter
  emits, and ``entity:<id>`` under any other scheme. It was previously minted
  under this report's own namespace, which dropped the scheme and gave two
  converters of one filing two different entities.
  """
  entity: dict[str, object] = {"name": entity_sqname(model.entity)}
  legal_name = _distinct_legal_name(model)
  if legal_name:
    entity["properties"] = [{"property": "rs:legalName", "value": legal_name}]
  return [entity]


def _distinct_legal_name(model: XbrlModel) -> str | None:
  """The legal name, when it says something the entity's name label does not.

  The parse sets the legal name to the name when the filing gives only one;
  writing that copy would put our vocabulary into every filing's document,
  so only a legal name that differs from the name is written.
  """
  legal_name = model.entity.legal_name
  return legal_name if legal_name and legal_name != model.entity.name else None


def _entity_labels(model: XbrlModel, default_language: str) -> list[dict[str, object]]:
  """The entity's name as a label object pointing at the entity (section 5.14).

  ``forObject`` is "any", and a reader holding the compiled model and nothing
  else — no ``dei`` facts, no EDGAR header — still needs a name to put on the
  report. The entity object itself carries only its SQName.
  """
  if not model.entity.name:
    return []
  return [
    {
      "forObject": entity_sqname(model.entity),
      "labelType": DEFAULT_LABEL_TYPE,
      "value": model.entity.name,
      "language": default_language,
    }
  ]


def _units(model: XbrlModel) -> list[dict[str, object]]:
  """Unit objects (section 8.2), one per distinct measure the facts use.

  A unit's ``dataType`` is the datatype of what it measures. A pure unit is
  not an object at all — it is no unit (section 8.5.2.3). A composite measure
  cannot be a QName, so it becomes a unit object of this report whose
  ``compositeUnitRepresentation`` is the unit string the facts carry, which is
  how section 8.2 says a reported unit string resolves to a defined unit.
  """
  units: list[dict[str, object]] = []
  seen: set[str] = set()
  for unit in model.units:
    qname = _unit_qname(unit.measure)
    if qname is None or qname in seen:
      continue
    seen.add(qname)
    if "/" in qname or "*" in qname:
      units.append(
        {
          "name": f"{REPORT_PREFIX}:unit-{len(seen)}",
          "dataType": _unit_datatype(qname),
          "compositeUnitRepresentation": [qname],
        }
      )
    else:
      units.append({"name": qname, "dataType": _unit_datatype(qname)})
  return units


def _unit_datatype(unit: str) -> str:
  """The datatype of a value measured in ``unit``; xs:decimal when unknown."""
  numerator, _, denominator = unit.partition("/")
  if numerator.startswith("iso4217:"):
    if denominator == "xbrla:shares":
      return "xbrlr:perShare"
    return "xbrlr:monetary" if not denominator else "xs:decimal"
  if unit == "xbrla:shares":
    return "xbrla:sharesType"
  return "xs:decimal"


def _unit_qname(measure: str) -> str | None:
  """A measure token as the unit a Tavi fact carries, or ``None`` for pure.

  A pure unit is no unit (section 8.5.2.3). A share count is measured in the
  accounting module's unit. Anything else keeps the filing's own token: an
  ISO 4217 code is already a QName under the reserved prefix, a bare UTR token
  is bound to ``utr``, and a composite measure (``iso4217:USD/xbrli:shares``)
  becomes the unit string representation section 8.2 says a fact may carry.
  """
  measure = measure.strip()
  if "/" in measure or "*" in measure:
    return "/".join(
      "*".join(_measure_qname(part) or "xbrlr:pure" for part in side.split("*"))
      for side in measure.split("/")
    )
  return _measure_qname(measure)


def _measure_qname(measure: str) -> str | None:
  local = measure.rsplit(":", 1)[-1]
  if local == "pure":
    return None
  if local == "shares":
    return "xbrla:shares"
  if ":" in measure:
    return measure
  return f"utr:{measure}"


def _concepts_and_headings(
  model: XbrlModel,
  gaps: GapReport,
  dimensional: Dimensional,
  prefix_for_uri: dict[str, str],
) -> tuple[list[dict[str, object]], list[dict[str, object]], list[dict[str, object]]]:
  """Split concepts into concept objects and heading objects.

  Section 5.3: a heading is an object with no reportable value that is still a
  component of the concept dimension — exactly an abstract XBRL element. A
  hypercube is one too: it is abstract, and the presentation tree hangs the
  axes and line items under it, so it must exist as an object for those
  relationships to resolve. Its dimensional meaning lives in the cube object
  the ``all`` arc became, under a different name, so there is no collision.

  Elements the dimensional pass claimed (axes, domains, members) are excluded:
  in Tavi they are dimension, domain class and member objects, and emitting
  them here as well would collide on the name (``oimte:duplicateObjects``). In
  XBRL they are all ``<xs:element>``, which is precisely the flattening Tavi
  undoes.

  Returns the concepts, the headings, and the datatype objects (section 11.1)
  the concepts reference — one per taxonomy-defined item type.
  """
  concepts: list[dict[str, object]] = []
  headings: list[dict[str, object]] = []
  datatypes: dict[str, dict[str, object]] = {}

  for qname in sorted(model.concepts):
    concept = model.concepts[qname]
    if qname in dimensional.claimed and not concept.is_hypercube_item:
      continue
    if concept.is_abstract:
      headings.append({"name": qname})
      continue

    obj: dict[str, object] = {"name": qname}
    datatype = _datatype_for(concept, gaps, prefix_for_uri, datatypes)
    if datatype:
      obj["dataType"] = datatype
    if concept.period_type:
      obj["periodType"] = concept.period_type
    if concept.nillable:
      # Section 5.2: nillable defaults to false, and a nil fact on a concept
      # that does not declare it is an error. Every us-gaap concept declares it.
      obj["nillable"] = True
    properties = _concept_properties(concept)
    if properties:
      obj["properties"] = properties
    concepts.append(obj)

  return concepts, headings, list(datatypes.values())


def _datatype_for(
  concept: Concept,
  gaps: GapReport,
  prefix_for_uri: dict[str, str],
  datatypes: dict[str, dict[str, object]],
) -> str | None:
  """The concept's datatype: a built-in where one exists, else its own.

  An item type with no built-in equivalent — dei:yesNoItemType, the DTR's
  percentItemType, a filer's own enumeration — is neither dropped nor folded to
  its base. It becomes a datatype object (section 11.1) named by its own QName
  with the XML Schema type it derives from, which is what Arelle's converter
  does and what keeps the concept's real type in the model. A concept requires
  a datatype, so an unmapped type used to leave the object invalid.
  """
  item_type = concept.item_type
  if not item_type:
    return None
  local = item_type.split(":", 1)[-1]
  datatype = ITEM_TYPE_DATATYPES.get(local)
  if datatype is not None:
    return datatype
  prefix = prefix_for_uri.get(concept.item_type_namespace or "")
  if prefix:
    name = f"{prefix}:{local}"
    if name not in datatypes:
      base = concept.base_xsd_type or ""
      datatypes[name] = {
        "name": name,
        "baseType": f"xs:{base}" if base in XSD_SIMPLE_TYPES else "xs:string",
      }
    gaps.custom_datatypes[name] = gaps.custom_datatypes.get(name, 0) + 1
    return name
  bucket = (
    gaps.item_types_without_builtin
    if local in ITEM_TYPES_WITHOUT_BUILTIN
    else gaps.item_types_unmapped_here
  )
  bucket[local] = bucket.get(local, 0) + 1
  return None


def _concept_properties(concept: Concept) -> list[dict[str, object]]:
  """Concept-level properties. Balance is the accounting module's (section 15.3.1)."""
  properties: list[dict[str, object]] = []
  if concept.balance:
    properties.append({"property": "xbrla:balance", "value": concept.balance})
  if concept.is_undeclared:
    properties.append({"property": "rs:undeclared", "value": True})
  return properties


def _labels(
  model: XbrlModel, gaps: GapReport, default_language: str
) -> list[dict[str, object]]:
  """Label objects (section 5.14): free-standing, pointing at ``forObject``.

  ``forObject`` is "any", so a label on an axis, domain or member is emitted
  unchanged — those objects still exist in the model, just under a different
  object type than they had in XBRL. A label's language is required; a label
  that arrived without one takes the filing's.
  """
  labels: list[dict[str, object]] = []
  for qname in sorted(model.concepts):
    for label in model.concepts[qname].labels:
      label_type = LABEL_ROLE_TYPES.get(label.role or "", None)
      if label_type is None:
        role = label.role or "(none)"
        gaps.unmapped_label_roles[role] = gaps.unmapped_label_roles.get(role, 0) + 1
        label_type = DEFAULT_LABEL_TYPE
      labels.append(
        {
          "forObject": qname,
          "labelType": label_type,
          "value": label.value or "",
          "language": label.language or default_language,
        }
      )
  return labels


def _networks_and_groups(
  model: XbrlModel, dimensional: Dimensional, default_language: str
) -> tuple[
  list[dict[str, object]],
  list[dict[str, object]],
  list[dict[str, object]],
  list[dict[str, object]],
]:
  """Networks (section 10.3) plus the groups (section 10.1) that carry them.

  An extended link role becomes a group: Tavi's group is the report section an
  ELR has always stood for, and it carries that role's presentation and
  calculation networks and the cube its definition linkbase declared.
  Definition networks themselves are held back for the cube pass — their
  arcroles are the raw material for ``cubeObject``.
  """
  networks: list[dict[str, object]] = []
  groups: list[dict[str, object]] = []
  group_contents: list[dict[str, object]] = []
  group_labels: list[dict[str, object]] = []
  group_names: dict[str, str] = {}
  definitions: dict[str, str] = {}
  documentations: dict[str, str] = {}
  for network in model.networks:
    if network.definition and network.role_uri not in definitions:
      definitions[network.role_uri] = network.definition
    if network.documentation and network.role_uri not in documentations:
      documentations[network.role_uri] = network.documentation

  def group_for(role_uri: str) -> str:
    group_name = group_names.get(role_uri)
    if group_name is None:
      group_name = f"{REPORT_PREFIX}:group-{len(group_names)}"
      group_names[role_uri] = group_name
      groups.append({"name": group_name, "groupURI": role_uri})
      definition = definitions.get(role_uri)
      if definition:
        # An extended link role's human-readable definition becomes a label on
        # the group, which is how the specification's own examples name a
        # group. A label requires a language (section 5.14.1); the definition
        # has none, so it takes the filing's.
        group_labels.append(
          {
            "forObject": group_name,
            "labelType": DEFAULT_LABEL_TYPE,
            "value": definition,
            "language": default_language,
          }
        )
      documentation = documentations.get(role_uri)
      if documentation:
        group_labels.append(
          {
            "forObject": group_name,
            "labelType": DOCUMENTATION_LABEL_TYPE,
            "value": documentation,
            "language": default_language,
          }
        )
    return group_name

  for index, network in enumerate(model.networks):
    if network.kind == "definition":
      continue
    relationship_type = (
      PRESENTATION_RELATIONSHIP
      if network.kind == "presentation"
      else CALCULATION_RELATIONSHIP
    )
    name = f"{REPORT_PREFIX}:network-{network.kind}-{index}"
    # Section 10.4: a network root is the target of a relationship whose source
    # is xbrl:rootSource. Those come first, so the roots read before the tree.
    roots = sorted({arc.from_qname for arc in network.arcs if arc.is_root})
    relationships: list[dict[str, object]] = [
      {"source": ROOT_SOURCE, "target": root, "order": float(position)}
      for position, root in enumerate(roots, start=1)
    ]
    relationships.extend(_relationship(arc, network) for arc in network.arcs)
    network_object: dict[str, object] = {
      "name": name,
      "relationshipTypeName": relationship_type,
      "relationships": relationships,
    }
    properties = _network_properties(network)
    if properties:
      network_object["properties"] = properties
    networks.append(network_object)
    group_contents.append({"groupName": group_for(network.role_uri), "forObject": name})

  # A cube joins the section whose definition linkbase declared its hypercube
  # (section 10.2: group contents name cubes as well as networks).
  for cube in dimensional.cubes:
    role_uri = dimensional.cube_roles.get(str(cube["name"]))
    if role_uri:
      group_contents.append(
        {"groupName": group_for(role_uri), "forObject": cube["name"]}
      )

  return networks, groups, group_contents, group_labels


def _relationship(arc: Arc, network: Network) -> dict[str, object]:
  """One relationship object (section 10.4), with its link properties."""
  entry: dict[str, object] = {"source": arc.from_qname, "target": arc.to_qname}
  if arc.order is not None:
    entry["order"] = arc.order
  properties: list[dict[str, object]] = []
  if network.kind == "calculation" and arc.weight is not None:
    # Section 14.3.1: weight is required on summation-item. Reconciliation is
    # deliberately absent — SPEC_AMBIGUITIES: reconciliation-required-but-unused.
    properties.append({"property": "xbrl:weight", "value": arc.weight})
  if arc.preferred_label:
    label_type = LABEL_ROLE_TYPES.get(arc.preferred_label)
    if label_type:
      properties.append({"property": "xbrl:preferredLabel", "value": label_type})
  if properties:
    entry["properties"] = properties
  return entry


def _facts(
  model: XbrlModel,
  gaps: GapReport,
  dimensional: Dimensional,
  fact_groups: dict[str, list[str]] | None = None,
  taken: set[str] | None = None,
) -> list[dict[str, object]]:
  """Fact objects (section 8.3) — the near-identity mapping.

  ``factDimensions`` is a flat name/value map over concept/period/unit/entity
  plus taxonomy-defined dimensions as peers, which is the shape the parse
  already produces.
  """
  periods = {period.id: period for period in model.periods}
  units = {unit.id: unit for unit in model.units}
  entity = entity_sqname(model.entity)
  facts: list[dict[str, object]] = []
  names = set(taken or ())

  for index, fact in enumerate(model.facts):
    concept = model.concepts.get(fact.concept_qname)
    period = periods.get(fact.period_id)
    dimensions: dict[str, object] = {"xbrl:concept": fact.concept_qname}
    if period is not None:
      dimensions["xbrl:period"] = _period_value(period)
      _record_period_semantics(period, gaps)
    dimensions["xbrl:entity"] = entity
    if fact.unit_id and fact.unit_id in units:
      unit = _unit_qname(units[fact.unit_id].measure)
      # A pure unit is equivalent to no unit, and a numeric fact without one is
      # read as xbrlr:pure (section 8.5.2.3), so the dimension is omitted — the
      # same convention as xBRL-JSON.
      if unit is not None:
        dimensions["xbrl:unit"] = unit
    # The language dimension applies to text facts (section 8.3), and the fact
    # value carries the same tag (section 8.4.1); both are written, as Arelle's
    # converter does. The parse captures the tag; it was previously dropped
    # here — the same fidelity bug the OIM diff found in the parse, one layer up.
    language = (
      language_tag(fact.language)
      if concept is not None and concept.is_text_fact
      else None
    )
    if language:
      dimensions["xbrl:language"] = language

    for qualifier in fact.dims:
      value = qualifier.member_qname or qualifier.typed_value
      if value is not None:
        dimensions[qualifier.axis_qname] = value

    signature = frozenset(qualifier.axis_qname for qualifier in fact.dims)
    if fact.dims:
      gaps.dimensional_facts += 1
    if not dimensional.covers(signature):
      gaps.facts_without_cube += 1

    entry: dict[str, object] = {
      "name": _fact_name(fact, index, names, gaps),
      "factDimensions": dimensions,
    }
    if not fact.is_nil:
      # A nil fact has no fact value; a reported one has exactly one, carrying
      # the lexical value as a string (SPEC_AMBIGUITIES: fact-value-literal-type).
      fact_value: dict[str, object] = {"value": _fact_value(fact)}
      if language:
        fact_value["language"] = language
      if fact.decimals is not None:
        decimals = _decimals(fact.decimals)
        if decimals is not None:
          fact_value["decimals"] = decimals
      entry["factValues"] = [fact_value]
    properties = (
      _provenance_properties(fact.provenance) if fact.provenance is not None else []
    )
    if fact.structure_id:
      properties.append({"property": "rs:structureId", "value": fact.structure_id})
    groups_of_fact = fact_groups.get(fact.id) if fact_groups else None
    if groups_of_fact:
      if len(groups_of_fact) == 1:
        properties.append({"property": LOCATION_PROPERTY, "value": groups_of_fact[0]})
      else:
        properties.append(
          {
            "property": SECTIONS_PROPERTY,
            "value": SECTIONS_DELIMITER.join(groups_of_fact),
          }
        )
    if properties:
      entry["properties"] = properties
    facts.append(entry)
  return facts


# The characters an SQName local name may not carry (section 3.3 / xbrl:SQName:
# an NCName that may also start with a digit).
_NOT_SQNAME_LOCAL = re.compile(r"[^A-Za-z0-9_.\-]")


def _fact_name(fact: XbrlFact, index: int, names: set[str], gaps: GapReport) -> str:
  """The fact's name (section 8.3.1): the producer's own id when it gave one.

  A fact that came through Arelle carries the parser's hash and no id of its
  own, and is named by position as before, so a filing's document is
  byte-identical to what it was. A fact a producer authored — a ledger's, a
  reader's — has no hash and keeps its id, under the report prefix: that is
  the slot the spec provides for a fact "so it can be referenced by other
  objects", and a round trip through Tavi used to rename every fact through it.
  An id that is not a valid local name is cleaned, and one that repeats or that
  names another object of the document is suffixed. Both are counted in the gap
  report.
  """
  if fact.source_hash is None and fact.id:
    local = fact.id
    prefix, _, rest = local.partition(":")
    if prefix == REPORT_PREFIX and rest:
      local = rest
    cleaned = _NOT_SQNAME_LOCAL.sub("-", local).strip("-") or f"f-{index}"
    name = f"{REPORT_PREFIX}:{cleaned}"
    while name in names:
      name = f"{name}-{index}"
    if name != f"{REPORT_PREFIX}:{local}":
      gaps.renamed_facts += 1
  else:
    name = f"{REPORT_PREFIX}:f-{index}"
    while name in names:
      name = f"{name}-{index}"
  names.add(name)
  return name


# Provenance on a fact, as model-defined properties (sections 5.13 / 11.6):
# PROV-O's terms where PROV-O has them, ours for the two it does not name.
PROVENANCE_PROPERTIES: tuple[tuple[str, str, str], ...] = (
  ("source", "prov:hadPrimarySource", "xs:anyURI"),
  ("kind", "rs:sourceKind", "xs:string"),
  ("content_hash", "rs:contentHash", "xs:string"),
  ("attributed_to", "prov:wasAttributedTo", "xs:anyURI"),
)


# On a domain class this emitter named: the element it stands in for, which is
# how the reader tells it from a domain class of the filing's own.
DOMAIN_ELEMENT_PROPERTY = "rs:domainElement"

# What an authored report carries that Tavi has no object for, as model-defined
# properties under the RoboSystems vocabulary (sections 5.13 / 11.6): the
# report's style, the entity's legal name, each network's structure, block
# type, fact set and order, and each fact's structure. A filing carries none
# of them, so its document declares and binds nothing new. The report's own IRI
# is not among them: the report namespace already names the report, and a
# filing's `report_uri` (its EDGAR document) would otherwise be written too.
REPORT_PROPERTIES: tuple[tuple[str, str, tuple[str, ...]], ...] = (
  ("rs:reportingStyle", "xs:string", ("xbrl:xbrlModelObject",)),
  ("rs:periodEndDate", "xs:date", ("xbrl:xbrlModelObject",)),
  ("rs:legalName", "xs:string", ("xbrl:entityObject",)),
  ("rs:blockType", "xs:string", ("xbrl:networkObject",)),
  ("rs:structureId", "xs:string", ("xbrl:networkObject", "xbrl:factObject")),
  ("rs:factSetId", "xs:string", ("xbrl:networkObject",)),
  ("rs:structureOrder", "xs:integer", ("xbrl:networkObject",)),
  # A member the filing names and no taxonomy it loaded declares (xbrlkit
  # #157): written as a concept object, since no domain lists it.
  ("rs:undeclared", "xs:boolean", ("xbrl:conceptObject",)),
  (DOMAIN_ELEMENT_PROPERTY, "xs:QName", ("xbrl:domainClassObject",)),
)


# The cover fact a filing states its period end in.
PERIOD_END_FACT = "dei:DocumentPeriodEndDate"

# Where a fact sits in the report. The draft's core ``xbrl:factLocation``
# (section 14.3.7) names one group per fact, so a fact that belongs to exactly
# one section carries it; a fact that belongs to more carries ``rs:groups``, a
# ``xbrlr:QNameSet`` written with the draft's JSON collection delimiter, a
# comma (section 11.2.2). See _fact_groups.
LOCATION_PROPERTY = "xbrl:factLocation"
SECTIONS_PROPERTY = "rs:groups"
SECTIONS_DELIMITER = ","


def _network_properties(network: Network) -> list[dict[str, object]]:
  properties: list[dict[str, object]] = []
  for qname, value in (
    ("rs:blockType", network.block_type),
    ("rs:structureId", network.structure_id),
    ("rs:factSetId", network.fact_set_id),
    ("rs:structureOrder", network.structure_order),
  ):
    if value is not None and value != "":
      properties.append({"property": qname, "value": value})
  return properties


def _report_properties_used(model: XbrlModel) -> set[str]:
  """The report properties this model has a value for."""
  used: set[str] = set()
  if model.filing.reporting_style:
    used.add("rs:reportingStyle")
  if _stated_period_end(model) is not None:
    used.add("rs:periodEndDate")
  if _distinct_legal_name(model):
    used.add("rs:legalName")
  for network in model.networks:
    if network.kind != "definition":
      used.update(str(entry["property"]) for entry in _network_properties(network))
  if any(fact.structure_id for fact in model.facts):
    used.add("rs:structureId")
  if any(concept.is_undeclared for concept in model.concepts.values()):
    used.add("rs:undeclared")
  return used


def _fact_groups(
  model: XbrlModel, groups: list[dict[str, object]]
) -> dict[str, list[str]]:
  """Fact id → the groups (report sections, section 10.1) it belongs to, as
  group names in document order.

  The draft's group contents name networks and cubes but not facts, and its
  ``xbrl:factLocation`` names one group per fact, so which facts a section
  shows is otherwise every reader's own inference. The rule is
  :func:`xbrlkit.information_block.fact_membership`, the same one the holon's
  fact sets are written from.
  """
  from xbrlkit.information_block import fact_membership, plan_blocks

  position = {str(g["groupURI"]): (i, str(g["name"])) for i, g in enumerate(groups)}
  by_fact: dict[str, list[tuple[int, str]]] = {}
  for role, facts in fact_membership(model, plan_blocks(model)).items():
    group = position.get(role)
    if group is None:
      continue
    for fact in facts:
      by_fact.setdefault(fact.id, []).append(group)
  return {fid: [name for _, name in sorted(set(gs))] for fid, gs in by_fact.items()}


# The level a role title spells out that heads its family: the statement, the
# note, the cover. Parentheticals, policies, tables and details sit under theirs.
_FAMILY_HEADS = frozenset({"statement", "note", "document", "other"})


def _group_tree(
  model: XbrlModel, groups: list[dict[str, object]]
) -> dict[str, object] | None:
  """The group tree (section 12.1): the report's sections in their order, each
  note over its policies, tables and details, each statement over its
  parenthetical, as ``xbrl:taxonomy-group`` relationships from
  ``xbrl:rootSource``.

  EDGAR filers write that hierarchy into their role definitions ("Leases",
  "Leases (Tables)", "Leases - Lease cost (Details)"), which
  :func:`xbrlkit.information_block.group_disclosures` reads back into families
  in EDGAR order; this writes the same families. A role folded into another as
  a second drawer of one section (``Role_1``) sits under it. A role with no
  presentation tree is scaffolding for a section named elsewhere and takes no
  place; a model with no section omits the tree, as section 14.1.5 allows.
  """
  from xbrlkit.information_block import group_disclosures, plan_blocks

  group_name = {str(g["groupURI"]): str(g["name"]) for g in groups}
  children: dict[str, list[str]] = {ROOT_SOURCE: []}
  for family in group_disclosures(plan_blocks(model)):
    blocks = [block for block in family.blocks if block.role_uri in group_name]
    if not blocks:
      continue
    head = next((b for b in blocks if b.level in _FAMILY_HEADS), blocks[0])
    children[ROOT_SOURCE].append(group_name[head.role_uri])
    children.setdefault(group_name[head.role_uri], []).extend(
      group_name[block.role_uri] for block in blocks if block is not head
    )
    for block in blocks:
      children.setdefault(group_name[block.role_uri], []).extend(
        group_name[role] for role in block.merged_roles if role in group_name
      )
  if not children[ROOT_SOURCE]:
    return None
  # The roots come first, as a network's do, so the top level reads before
  # the branches; each parent numbers its own children once.
  return {
    "name": f"{REPORT_PREFIX}:ReportGroupTree",
    "relationships": [
      {"source": source, "target": target, "order": float(position)}
      for source, targets in children.items()
      for position, target in enumerate(targets, start=1)
    ],
  }


def _property_types(
  model: XbrlModel, *, sections: bool = False, domain_element: str | None = None
) -> list[dict[str, object]]:
  """The property type objects (section 11.6) the model's properties need.

  Declared only when something carries the property: section 3.1 forbids a
  property no type declares, and the type is what makes the property mean
  the same thing to the next reader. ``definitional`` is false — where a fact
  came from, or which structure a network renders, is contextual metadata,
  not part of the object's identity (11.6.1).
  """
  types: list[dict[str, object]] = []
  if any(fact.provenance is not None for fact in model.facts):
    types.extend(
      {
        "name": qname,
        "dataType": datatype,
        "definitional": False,
        "allowedObjects": ["xbrl:factObject"],
      }
      for _, qname, datatype in PROVENANCE_PROPERTIES
    )
  if sections:
    types.append(
      {
        "name": SECTIONS_PROPERTY,
        "dataType": "xbrlr:QNameSet",
        "definitional": False,
        "allowedObjects": ["xbrl:factObject"],
      }
    )
  used = _report_properties_used(model)
  types.extend(
    {
      "name": qname,
      "dataType": datatype,
      "definitional": False,
      "allowedObjects": list(allowed),
    }
    for qname, datatype, allowed in REPORT_PROPERTIES
    if qname in used
  )
  if domain_element is not None:
    types.append(
      {
        "name": domain_element,
        "dataType": "xs:QName",
        "definitional": False,
        "allowedObjects": ["xbrl:domainClassObject"],
      }
    )
  return types


def _provenance_properties(provenance: FactProvenance) -> list[dict[str, object]]:
  return [
    {"property": qname, "value": getattr(provenance, attr)}
    for attr, qname, _ in PROVENANCE_PROPERTIES
    if getattr(provenance, attr)
  ]


def _fact_value(fact: XbrlFact) -> str | None:
  """The reported lexical value, as a string.

  The parse keeps the value as reported (``value_str``) for every fact; the
  numeric form is a convenience derived from it. A number is written from the
  lexical value, not the float, so ``24575000000`` does not become
  ``24575000000.0`` and a precise decimal is not rounded through binary.
  """
  if fact.value_str is not None:
    return fact.value_str
  if fact.numeric_value is None:
    return None
  number = fact.numeric_value
  return str(int(number)) if number.is_integer() else repr(number)


def _period_value(period: Period) -> str:
  """A period as an ISO 8601 interval of dateTimes (section 8.5.2.2).

  The built-in ``xbrlr:periodString`` requires ``xs:dateTime`` values with the
  time component present, so the parse's human-facing dates are rolled forward
  onto the exclusive end — the same literal the OIM projection writes for the
  same fact. See SPEC_AMBIGUITIES: period-literal-form.
  """
  return period_interval(period)


def _record_period_semantics(period: Period, gaps: GapReport) -> None:
  """Record period meaning that Tavi's bare interval cannot carry.

  ``xbrl:period`` is an ISO 8601 interval and nothing else. The four fields the
  parse derives — the duration bucket and the calendar placement — have no home
  in the model, and neither does the YTD-vs-standalone distinction that every
  consumer has to reconstruct before it can compute a quarter from cumulative
  figures. This is the concrete form of the gap.
  """
  if period.duration_type is None and period.calendar_period_key is None:
    return
  entry = {
    "period": _period_value(period),
    "duration_type": period.duration_type,
    "calendar_year": period.calendar_year,
    "calendar_quarter": period.calendar_quarter,
    "calendar_period_key": period.calendar_period_key,
  }
  if entry not in gaps.dropped_period_semantics:
    gaps.dropped_period_semantics.append(entry)


def _decimals(value: str) -> int | None:
  """``decimals`` is an integer in Tavi; INF means infinitely precise (absent)."""
  if value.upper() in ("INF", "INFINITY"):
    return None
  try:
    return int(value)
  except ValueError:
    return None
