import zipfile, re
zp = r'C:\Github\investment-agent\config\.cache\edinet\zips\S100VWVY.zip'
with zipfile.ZipFile(zp) as zf:
    name = [n for n in zf.namelist() if n.startswith('XBRL/PublicDoc/') and n.endswith('.xbrl')][0]
    content = zf.read(name).decode('utf-8','replace')

print('--- NetSalesSummaryOfBusinessResults ---')
for m in re.finditer(r'<jpcrp_cor:NetSalesSummaryOfBusinessResults\s+[^>]*contextRef="([^"]+)"[^>]*>([^<]+)<', content):
    print(m.group(1), '=', m.group(2))

print('--- All Revenue tags with context ---')
for m in re.finditer(r'<([a-zA-Z_]+:[A-Za-z]*Revenue[A-Za-z]*)\s+[^>]*contextRef="([^"]+)"[^>]*>([^<]+)<', content):
    print(m.group(1), '|', m.group(2), '=', m.group(3)[:30])

print('--- All Sales tags with context (top20) ---')
i=0
for m in re.finditer(r'<([a-zA-Z_]+:[A-Za-z]*Sales[A-Za-z]*)\s+[^>]*contextRef="([^"]+)"[^>]*>([^<]+)<', content):
    print(m.group(1), '|', m.group(2), '=', m.group(3)[:30])
    i+=1
    if i>=20: break
