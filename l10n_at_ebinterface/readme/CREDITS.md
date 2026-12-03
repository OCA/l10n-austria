ebInterface is the Austrian e-invoicing standard of
[AUSTRIAPRO](https://www.wko.at/netzwerke/austriapro-ebinterface-electronic-invoicing)
(Austrian Federal Economic Chamber).

The schemas in `data/` are not covered by the AGPL license of this module:

- `data/6p0/Invoice.xsd` and `data/6p1/Invoice.xsd`: copyright AUSTRIAPRO, from
  [austriapro/ebinterface-standards](https://github.com/austriapro/ebinterface-standards).
  According to [WKO](https://www.wko.at/netzwerke/was-ist-ebinterface), the standard
  is free of charge for implementation.
- `data/bund/ebinterface-6.1-bund.xsd`: copyright BRZ GmbH, all rights reserved, from
  [e-Rechnung.gv.at](https://www.erechnung.gv.at/erb/de_AT/tec_formats_ebinterface).
  It is only used in a test, to check the export against the rules of the federal
  government. It is removed on request of the copyright holder.

The files are unchanged except for trailing whitespace.
