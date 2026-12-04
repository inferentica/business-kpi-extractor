"""Chart amounts on their way to L5 (contract v2 sections 8.1 and 8.5), with publication on only: an amount a slide
gives only as a printed share of a printed total (steps/chart_slides.py: ASML's pies) is never page evidence itself;
it becomes a `share_of_total` derivation of two supporting observations, each a printed label of the slide picture
(readers/charts.py `chart_label_evidence`, `value_source: printed_label`):
- SHARE: the share's label ("23%"), a percent observation under the line's own group (`<kpi>_share`);
- TOTAL: the total the slide prints beside the pie (readers/chart_totals.py: "Net system sales 8.4 billion"), under the
  pie's group (`total`), with the value v1 multiplied by (the release's figure) and the slide's printing as its evidence:
  the backend's printed-value rule decides whether that printing is that value.
Both cite the one slide picture, registered from the bytes fetched (capture `download`), so section 8.5's common document
holds when both labels reopen. What is not read this way is held with its reason: no label reopened (one OCR family is
all a printed label has; a box that does not reopen gives no record), no total printed on the slide (the amount's total
then lives in another document, and section 8.5 refuses), or a pie whose shares do not add up to exactly 100 (v1 scales
each share to their sum, which the rule does not reproduce). Measured geometry never becomes evidence. The v1 rows are
untouched.
"""
from __future__ import annotations

import io

from ..documents.page_records import PageSource
from ..readers.chart_totals import printed_total
from ..readers.charts import ChartBreakdown, NotPrintedError, PrintedLabel, chart_label_evidence
from ..sources.capture import disclosure, file_name
from ..sources.documents import SourceDocument, reader_version
from .publish import EvidencedReading
from .publish_derived import DerivedReading


def _supporting(row: dict, kpi_key: str, value, unit: str, currency, evidence, document: dict) -> EvidencedReading:
    keys = {name: row[name] for name in ("group_key", "fiscal_year", "fiscal_period", "period_end", "source_accession",
                                         "filed_at") if name in row}
    return EvidencedReading({**keys, "kpi_key": kpi_key, "value": value, "unit": unit, "currency": currency,
                             "validation_status": "verified", "method": "supporting"}, (evidence,), documents=(document,),
                            path="chart_share", role="supporting")


class ChartEvidence:
    """Needs the pipeline's `_l5_company`; `_l5_keep_chart` is called by steps/chart_slides.py for each pie it stored."""

    def _l5_keep_chart(self, chart, rows: list[dict], image: bytes, words, link: str, ref) -> None:
        if getattr(self, "_l5_company", None) is not None and isinstance(chart, ChartBreakdown) and rows:
            self.__dict__.setdefault("_l5_charts", []).append((chart, rows, image, words, link, ref))

    def _l5_chart_derived(self) -> list:
        out: list = []
        for chart, rows, image, words, link, ref in self.__dict__.get("_l5_charts", []):
            out += self._l5_chart_amounts(chart, rows, image, words, link, ref)
        return out

    def _l5_chart_amounts(self, chart, rows, image, words, link, ref) -> list:
        from PIL import Image

        company_id, cik = self._l5_company
        at, precision, basis = disclosure(ref)
        source = SourceDocument.from_bytes(image, company_id=company_id, cik=cik, document=file_name(link),
                                           document_type="presentation", url=link, capture="download",
                                           accession=ref.accession, form=ref.form, disclosed_at=at,
                                           disclosed_precision=precision, disclosed_basis=basis)
        page = PageSource(document=source.document, content=image, document_ref=source.document_ref,
                          accession=ref.accession, published_at=at, published_precision=precision,
                          published_confidence="source")
        size = Image.open(io.BytesIO(image)).size
        found = printed_total(words, chart)
        total = None
        if found is not None:
            try:
                label = PrintedLabel(found["text"], found["bbox"], found["series"], found["category"], found["header"])
                total = chart_label_evidence(page, label, reader_version=reader_version(), image_size=size,
                                             scale_text=found["scale"])
            except NotPrintedError:
                total = None
        out = []
        for row in rows:
            hold = ("the slide prints no total beside this pie: the amount's total is in another document (section 8.5)"
                    if found is None else "the slide's total label does not reopen in the picture" if total is None
                    else "the pie's shares do not add up to exactly 100, so v1 scaled each share to their sum"
                    if not chart.exact else "")
            label = chart.labels.get(row["kpi_label"])
            try:
                share = chart_label_evidence(page, label, reader_version=reader_version(), image_size=size) if label else None
            except NotPrintedError:
                share = None
            if share is None:
                hold = hold or "the share's printed label does not reopen in the picture"
            if hold:
                out.append(DerivedReading(row, path="chart_share", hold=hold))
                continue
            document = source.payload()
            inputs = {"SHARE": _supporting(row, f"{row['kpi_key']}_share", chart.shares[row["kpi_label"]], "percent", None,
                                           share, document),
                      "TOTAL": _supporting(row, "total", (row.get("locator") or {}).get("total"), "currency",
                                           row.get("currency"), total, document)}
            out.append(DerivedReading(row, inputs, path="chart_share"))
        return out
