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

| Rule set | Required | Recommended |
| --- | --- | --- |
| CNC machined parts, metal fabrication, custom parts | drawing, material, quantity | tolerance, surface finish, delivery date, destination, Incoterm |
| Sheet metal | drawing, material, thickness, quantity | the same recommended fields |
| Injection molding | drawing, material, quantity, tooling | annual volume, plus the recommended fields above |
| Spare parts | product, quantity, and a part number or a machine model | delivery date, destination, Incoterm |
| Machines and equipment | product, specification, quantity | power supply, certification, delivery terms |
| Heavy machinery | product, specification, quantity, destination | power supply, certification, delivery date, Incoterm |
| Construction machinery | product, specification, quantity, destination | emission standard, certification, delivery date, Incoterm |
| Engineering vehicles | product, specification, quantity, destination | emission standard, steering side, delivery date, Incoterm |
| Transportation equipment | product, specification, quantity, destination | certification, delivery date, Incoterm |

One of a pair is enough. For spare parts, a part number or a machine model satisfies the pair. The other
then becomes recommended.

The email, the CRM notes, and the attachment extractions are read together. A quantity in the email and
a material in the attached parts list both count. A drawing number written in the email counts as a drawing.
Tolerance, surface finish, and thickness may be left to a 2D drawing that came with the inquiry.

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
- A file that was not extracted is reported as not fully read. The buyer is not asked again for a value that may already be in that file.
- Existing stored decisions without these two fields stay valid. The fields are optional in the schema.
