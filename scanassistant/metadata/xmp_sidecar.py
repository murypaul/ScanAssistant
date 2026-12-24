"""XMP provenance sidecar for the ingested RAW.

Independent of exiftool: a plain XMP/RDF text template written directly.
Written alongside ingestion if `options.raw_xmp_sidecar` (default true).
Minimal content: `dc:identifier` (inventory name), `dc:source` (original
camera file name), `dc:creator` (operator). Campaign naming by idno adds the
idno (`Iptc4xmpExt:AOSourceInvNo`) and, for the colour chart photo,
`dc:type` = `colour-chart`.
"""

from __future__ import annotations

from xml.sax.saxutils import escape

_TEMPLATE = """<?xpacket begin="﻿" id="W5M0MpCehiHzreSzNTczkc9d"?>
<x:xmpmeta xmlns:x="adobe:ns:meta/">
  <rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">
    <rdf:Description rdf:about=""
        xmlns:dc="http://purl.org/dc/elements/1.1/">
      <dc:identifier>{identifier}</dc:identifier>
      <dc:source>{source}</dc:source>
      <dc:creator>
        <rdf:Bag>
          <rdf:li>{creator}</rdf:li>
        </rdf:Bag>
      </dc:creator>{chart}
    </rdf:Description>{idno}
  </rdf:RDF>
</x:xmpmeta>
<?xpacket end="w"?>
"""

_CHART = """
      <dc:type>
        <rdf:Bag>
          <rdf:li>colour-chart</rdf:li>
        </rdf:Bag>
      </dc:type>"""

_IDNO = """
    <rdf:Description rdf:about=""
        xmlns:Iptc4xmpExt="http://iptc.org/std/Iptc4xmpExt/2008-02-29/">
      <Iptc4xmpExt:ArtworkOrObject>
        <rdf:Bag>
          <rdf:li rdf:parseType="Resource">
            <Iptc4xmpExt:AOSourceInvNo>{idno}</Iptc4xmpExt:AOSourceInvNo>
          </rdf:li>
        </rdf:Bag>
      </Iptc4xmpExt:ArtworkOrObject>
    </rdf:Description>"""


def rename_in_raw_sidecar(content: str, old: str, new: str) -> str:
    """Replaces the inventory name; content without it is returned unchanged."""
    element = "<dc:identifier>{}</dc:identifier>"
    return content.replace(element.format(escape(old)), element.format(escape(new)))


def render_raw_sidecar(
    *, identifier: str, source: str, creator: str, idno: str = "", chart: bool = False
) -> str:
    """Builds the minimal XMP/RDF content of a RAW sidecar."""
    return _TEMPLATE.format(
        identifier=escape(identifier),
        source=escape(source),
        creator=escape(creator),
        chart=_CHART if chart else "",
        idno=_IDNO.format(idno=escape(idno)) if idno else "",
    )
