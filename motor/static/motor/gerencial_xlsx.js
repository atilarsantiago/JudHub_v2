/*XLSX_INI*/
// Gera um .xlsx de verdade (padrão Office Open XML), sem bibliotecas externas.
const CRC_T = (() => { const t = new Uint32Array(256); for (let n = 0; n < 256; n++){ let c = n; for (let k = 0; k < 8; k++) c = c & 1 ? 0xEDB88320 ^ (c >>> 1) : c >>> 1; t[n] = c >>> 0; } return t; })();
function crc32(u){ let c = 0xFFFFFFFF; for (let i = 0; i < u.length; i++) c = CRC_T[(c ^ u[i]) & 255] ^ (c >>> 8); return (c ^ 0xFFFFFFFF) >>> 0; }
async function deflateRaw(u){ try { if (typeof CompressionStream === 'undefined') return null; const cs = new CompressionStream('deflate-raw'); return new Uint8Array(await new Response(new Blob([u]).stream().pipeThrough(cs)).arrayBuffer()); } catch(e){ return null; } }
async function zipFiles(files){ // files: [[nome, texto]]
  const enc = new TextEncoder(), parts = [], cen = []; let off = 0;
  for (const [name, txt] of files){
    const data = enc.encode(txt), nm = enc.encode(name), crc = crc32(data); let comp = await deflateRaw(data), method = 8;
    if (!comp){ comp = data; method = 0; }
    const h = new DataView(new ArrayBuffer(30)); h.setUint32(0, 0x04034b50, true); h.setUint16(4, 20, true); h.setUint16(6, 0x0800, true); h.setUint16(8, method, true); h.setUint16(10, 0, true); h.setUint16(12, 0x21, true);
    h.setUint32(14, crc, true); h.setUint32(18, comp.length, true); h.setUint32(22, data.length, true); h.setUint16(26, nm.length, true); h.setUint16(28, 0, true);
    parts.push(new Uint8Array(h.buffer), nm, comp);
    const c = new DataView(new ArrayBuffer(46)); c.setUint32(0, 0x02014b50, true); c.setUint16(4, 20, true); c.setUint16(6, 20, true); c.setUint16(8, 0x0800, true); c.setUint16(10, method, true); c.setUint16(12, 0, true); c.setUint16(14, 0x21, true);
    c.setUint32(16, crc, true); c.setUint32(20, comp.length, true); c.setUint32(24, data.length, true); c.setUint16(28, nm.length, true); c.setUint32(42, off, true);
    cen.push(new Uint8Array(c.buffer), nm); off += 30 + nm.length + comp.length; }
  const cs = cen.reduce((s, x) => s + x.length, 0), e = new DataView(new ArrayBuffer(22));
  e.setUint32(0, 0x06054b50, true); e.setUint16(8, files.length, true); e.setUint16(10, files.length, true); e.setUint32(12, cs, true); e.setUint32(16, off, true);
  return new Blob([...parts, ...cen, new Uint8Array(e.buffer)], {type:'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'}); }
const xe = s => String(s).replace(/[\u0000-\u0008\u000B\u000C\u000E-\u001F]/g, '').replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;').replace(/"/g,'&quot;');
function colName(n){ let s = ''; n++; while (n){ const m = (n - 1) % 26; s = String.fromCharCode(65 + m) + s; n = Math.floor((n - 1) / 26); } return s; }
// head: [{t:texto, g:'g0'..'g4', w:largura, num:bool, money:bool}]; rows: [[valor, faltando(bool)]]
function xlsxSheet(head, rows){
  const GC = {g0:'1B3A6B',g1:'2F6DB5',g2:'0F7C8C',g3:'B7791F',g4:'E4572E'}, BG = {g0:'FFFFFF',g1:'F4F8FD',g2:'F1F9FA',g3:'FFFAF0',g4:'FFFFFF'}, GS = ['g0','g1','g2','g3','g4'];
  // estilos: 1..5 cabeçalho por grupo; 6..10 corpo por grupo; 11..15 corpo numérico (moeda) por grupo; 16 faltando; 17 texto vermelho (pendências)
  const fills = ['<fill><patternFill patternType="none"/></fill>','<fill><patternFill patternType="gray125"/></fill>'].concat(GS.map(g => '<fill><patternFill patternType="solid"><fgColor rgb="FF' + GC[g] + '"/></patternFill></fill>'), GS.map(g => '<fill><patternFill patternType="solid"><fgColor rgb="FF' + BG[g] + '"/></patternFill></fill>'), ['<fill><patternFill patternType="solid"><fgColor rgb="FFFDE3DA"/></patternFill></fill>']);
  const xf = ['<xf numFmtId="0" fontId="0" fillId="0" borderId="0"/>'];
  GS.forEach((g,j) => xf.push('<xf numFmtId="0" fontId="1" fillId="' + (2 + j) + '" borderId="1" applyFont="1" applyFill="1" applyBorder="1" applyAlignment="1"><alignment wrapText="1" vertical="center"/></xf>'));
  GS.forEach((g,j) => xf.push('<xf numFmtId="0" fontId="0" fillId="' + (7 + j) + '" borderId="1" applyFill="1" applyBorder="1"/>'));
  GS.forEach((g,j) => xf.push('<xf numFmtId="4" fontId="0" fillId="' + (7 + j) + '" borderId="1" applyNumberFormat="1" applyFill="1" applyBorder="1"/>'));
  xf.push('<xf numFmtId="0" fontId="2" fillId="12" borderId="1" applyFont="1" applyFill="1" applyBorder="1"/>');
  xf.push('<xf numFmtId="0" fontId="2" fillId="0" borderId="1" applyFont="1" applyBorder="1"/>');
  const styles = '<?xml version="1.0" encoding="UTF-8" standalone="yes"?><styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><fonts count="3"><font><sz val="10"/><name val="Arial"/></font><font><b/><sz val="10"/><color rgb="FFFFFFFF"/><name val="Arial"/></font><font><b/><sz val="10"/><color rgb="FFB83A17"/><name val="Arial"/></font></fonts><fills count="' + fills.length + '">' + fills.join('') + '</fills><borders count="2"><border/><border><left/><right/><top/><bottom style="thin"><color rgb="FFEDF1F5"/></bottom><diagonal/></border></borders><cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs><cellXfs count="' + xf.length + '">' + xf.join('') + '</cellXfs><cellStyles count="1"><cellStyle name="Normal" xfId="0" builtinId="0"/></cellStyles></styleSheet>';
  const gi = g => GS.indexOf(g);
  const out = []; const cn = head.map((h,j) => colName(j));
  out.push('<row r="1" ht="30" customHeight="1">' + head.map((h,j) => '<c r="' + cn[j] + '1" t="inlineStr" s="' + (1 + gi(h.g)) + '"><is><t>' + xe(h.t) + '</t></is></c>').join('') + '</row>');
  rows.forEach((r, k) => { const n = k + 2; let s = '<row r="' + n + '">';
    r.forEach((z, j) => { const h = head[j], ref = cn[j] + n; let val = z[0]; const miss = z[1];
      if (miss && (val === '' || val == null)) val = 'FALTA';
      if (val === '' || val == null){ if (miss) s += '<c r="' + ref + '" s="16"/>'; return; }
      if (h.num && typeof val === 'number' && isFinite(val)) s += '<c r="' + ref + '" s="' + (miss ? 16 : (h.money ? 11 : 6) + gi(h.g)) + '"><v>' + val + '</v></c>';
      else s += '<c r="' + ref + '" t="inlineStr" s="' + (miss ? 16 : (h.g === 'g4' ? 17 : 6 + gi(h.g))) + '"><is><t xml:space="preserve">' + xe(val) + '</t></is></c>'; });
    out.push(s + '</row>'); });
  const last = colName(head.length - 1) + (rows.length + 1);
  const sheet = '<?xml version="1.0" encoding="UTF-8" standalone="yes"?><worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><dimension ref="A1:' + last + '"/><sheetViews><sheetView workbookViewId="0"><pane ySplit="1" topLeftCell="A2" activePane="bottomLeft" state="frozen"/></sheetView></sheetViews><sheetFormatPr defaultRowHeight="15"/><cols>' + head.map((h,j) => '<col min="' + (j + 1) + '" max="' + (j + 1) + '" width="' + (h.w || 14) + '" customWidth="1"/>').join('') + '</cols><sheetData>' + out.join('') + '</sheetData><autoFilter ref="A1:' + last + '"/></worksheet>';
  return [styles, sheet]; }
// várias abas: sheets = [{name, head, rows}]
async function xlsxBook(sheets){ let styles = ''; const xs = sheets.map(o => { const r = xlsxSheet(o.head, o.rows); styles = r[0]; return r[1]; });
  const ct = sheets.map((o, j) => '<Override PartName="/xl/worksheets/sheet' + (j + 1) + '.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>').join('');
  const files = [
    ['[Content_Types].xml', '<?xml version="1.0" encoding="UTF-8" standalone="yes"?><Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"><Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/><Default Extension="xml" ContentType="application/xml"/><Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>' + ct + '<Override PartName="/xl/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/></Types>'],
    ['_rels/.rels', '<?xml version="1.0" encoding="UTF-8" standalone="yes"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/></Relationships>'],
    ['xl/workbook.xml', '<?xml version="1.0" encoding="UTF-8" standalone="yes"?><workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><sheets>' + sheets.map((o, j) => '<sheet name="' + xe(o.name) + '" sheetId="' + (j + 1) + '" r:id="rId' + (j + 1) + '"/>').join('') + '</sheets><definedNames>' + sheets.map((o, j) => '<definedName name="_xlnm._FilterDatabase" localSheetId="' + j + '" hidden="1">\'' + xe(o.name) + '\'!$A$1:$' + colName(o.head.length - 1) + '$' + (o.rows.length + 1) + '</definedName>').join('') + '</definedNames></workbook>'],
    ['xl/_rels/workbook.xml.rels', '<?xml version="1.0" encoding="UTF-8" standalone="yes"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">' + sheets.map((o, j) => '<Relationship Id="rId' + (j + 1) + '" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet' + (j + 1) + '.xml"/>').join('') + '<Relationship Id="rId' + (sheets.length + 1) + '" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/></Relationships>'],
    ['xl/styles.xml', styles]].concat(xs.map((x, j) => ['xl/worksheets/sheet' + (j + 1) + '.xml', x]));
  return zipFiles(files); }
async function xlsxBlob(head, rows, sheetName){ return xlsxBook([{name:sheetName, head, rows}]); }
/*XLSX_FIM*/
