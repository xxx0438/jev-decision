# Missing information and quote readiness

`inquiry_triage` and `inquiry_classification` now also return `missing_fields` and `quote_readiness`.
The other decision fields are unchanged. These two fields are filled by rules, for every backend.
A model is not asked for them.

> **Status: 未评测 (not evaluated).** The rules have not been measured on real RFQs. There is no accuracy number.

## What the buyer still needs to say

Each item in `missing_fields` has:

| Key | Meaning |
| --- | --- |
| `field` | The missing quote field, such as `quantity` or `drawing` |
| `importance` | `required` blocks a quote. `recommended` changes the price, but a quote can state an assumption |
| `why_it_matters` | Why the seller needs it. Chinese when the inquiry is in Chinese, otherwise English |
| `suggested_question` | A question to send the buyer, in the buyer's language |
| `incomplete_rows` | Present only when some rows of a parts list lack the value and other rows have it |

The question text is fixed. It does not copy the buyer's name, email, or message, so it is safe to keep
in the append-only classification history.

Languages: English, Chinese, Spanish, Portuguese, French, German, Russian. A `language` on the inquiry wins.
Otherwise the language is detected from the message. If it cannot be told, the question is in English and
`quote_readiness.reasons` includes `LANGUAGE_NOT_SUPPORTED`.

## Quote readiness

| Key | Meaning |
| --- | --- |
| `status` | `ready`, `needs_info`, or `not_quotable` |
| `score` | 0 to 100. A ready inquiry scores 80 to 100. One that needs information never scores above 79 |
| `reasons` | Fixed codes, listed below |
| `rule_set` | Which required-field rules were used. `null` when the inquiry is not quotable |
| `provided_fields` | Fields that were found, and whether they came from the email, CRM notes, an attachment, or a drawing |
| `question_language` | Language of `suggested_question` |

`ready` means every required field for that rule set was found. It does not mean the price is known.

`not_quotable` is used for spam, automatic replies, marketing, partnership pitches, support requests,
follow-ups on an existing quote or order, and messages that do not ask for a product.

## Required fields

The product category chooses the rules. A drawing, a material, and a quantity are required for parts
made to a drawing. Machines also need a specification. Heavy machinery, construction machinery,
engineering vehicles, and transportation equipment also need a destination.

| Rule set | Used for | Required | Recommended |
| --- | --- | --- | --- |
| `cnc_machined_parts` | CNC parts made to a drawing. A CNC machine tool uses `cnc_machinery` instead | drawing, material, quantity | tolerance, surface finish, delivery date, destination, Incoterm |
| `cnc_machinery` | A lathe, machining center, or other CNC machine | product, specification, quantity | power supply, certification, delivery date, destination, Incoterm |
| Metal fabrication, custom parts | Welded or otherwise made-to-drawing parts that are not sheet metal | drawing, material, quantity | tolerance, surface finish, delivery date, destination, Incoterm |
| Sheet metal | Cut, bent, or stamped sheet | drawing, material, thickness, quantity | the same recommended fields as CNC parts |
| Injection molding | Molded plastic parts | drawing, material, quantity, tooling | annual volume, plus the recommended fields above |
| Spare parts | A replacement part, not a whole machine | product, quantity, and a part number or a machine model | delivery date, destination, Incoterm |
| `mechanical_equipment` and other machines | Pumps, gearboxes, and similar equipment | product, specification, quantity | power supply, certification, delivery date, destination, Incoterm |
| Heavy machinery | Mining, lifting, and other heavy equipment | product, specification, quantity, destination | power supply, certification, delivery date, Incoterm |
| Construction machinery | Excavators, loaders, and similar machines | product, specification, quantity, destination | emission standard, certification, delivery date, Incoterm |
| Engineering vehicles | Cranes, dump trucks, and similar vehicles | product, specification, quantity, destination | emission standard, steering side, delivery date, Incoterm |
| Transportation equipment | Vehicles and transport equipment | product, specification, quantity, destination | certification, delivery date, Incoterm |

CNC parts need the drawing, the material, and the quantity, because those three decide the process and the price. A CNC machine needs a specification instead of a drawing. Sheet metal also needs thickness. Injection molding also needs to know who supplies the tooling. Spare parts need a part number or the machine they fit. Heavy machinery, construction machinery, engineering vehicles, and transportation equipment also need a destination, because the destination changes the rules and a large part of the cost. Mechanical equipment needs a product, a specification, and a quantity. Destination stays recommended for it.

One of a pair is enough. For spare parts, a part number or a machine model satisfies the pair. The other
then becomes recommended.

The email, the CRM notes, and the attachment extractions are read together. A quantity in the email and
a material in the attached parts list both count. A drawing number written in the email counts as a drawing.
Thickness written in an attachment counts when the file was read, in millimetres or inches, as written.
The two systems are not converted into each other.

A file that returned `no_text`, `encrypted`, `failed`, or another unread status does not fill quote fields.
A drawing file counts as a drawing when its name or type says so. Tolerance, surface finish, and thickness
are taken from that drawing only when the file was read with status `ok`. An unread scan does not supply them.
The result then includes `ATTACHMENT_NOT_FULLY_READ`.

## Reasons

| Code | Meaning |
| --- | --- |
| `REQUIRED_INFO_COMPLETE` | Every required field was found |
| `REQUIRED_INFO_MISSING` | At least one required field is missing |
| `RECOMMENDED_INFO_MISSING` | A recommended field is missing |
| `PARTS_LIST_ROWS_INCOMPLETE` | Some rows of a parts list lack a required value |
| `ATTACHMENT_NOT_FULLY_READ` | A file was not fully read. Look at it before asking the buyer |
| `MENTIONED_ATTACHMENT_NOT_SEEN` | The message mentions a file that was not in the input |
| `LANGUAGE_NOT_SUPPORTED` | The message may say more than the rules can read |
| `SPAM`, `AUTOMATIC_MESSAGE`, `MARKETING_OR_PARTNERSHIP`, `SUPPORT_REQUEST`, `EXISTING_QUOTE_OR_ORDER`, `NO_PRODUCT_REQUEST` | Why the inquiry is not quotable |

## Categories

These product categories are built in, with English, Chinese, and other European-language keywords:
`injection_molding`, `sheet_metal`, `heavy_machinery`, `construction_machinery`, `engineering_vehicles`,
`mechanical_equipment`, `transportation_equipment`, and `spare_parts`.

Sheet metal is its own category. Injection molding is its own category. A request for a machine that
also mentions spare parts stays a machine category. A request only for spare parts is `spare_parts`.

## Limits

- The rules read what is written. They do not open a drawing to see whether a tolerance is on it.
- A bare length such as `120 mm` is not read as sheet thickness.
- A file that was not extracted is reported as not fully read. The buyer is not asked again for a value that may already be in that file.
- Existing stored decisions without these two fields stay valid. The fields are optional in the schema.
  The published contract is [`schemas/jev-decision-output-1.0.0.schema.json`](../schemas/jev-decision-output-1.0.0.schema.json).
