"""Match an entire standalone utterance, never a keyword inside a question."""
import re,unicodedata
DEFAULT_PHRASES=['koniec','stop','dziękuję','dzięki','to wszystko','wystarczy','nie trzeba',
 'do widzenia','zakończ rozmowę','koniec rozmowy','dziękuję bardzo','dzięki wielkie',
 'dziękuję to wszystko','dzięki to wszystko','proszę zakończ rozmowę','stop proszę']
def normalize(text):
    text=''.join(c for c in unicodedata.normalize('NFKD',text.casefold().replace('ł','l').replace('đ','d')) if not unicodedata.combining(c))
    return ' '.join(re.findall(r'[a-z0-9]+',text))
def matches(text,phrases=DEFAULT_PHRASES):
    if not isinstance(text,str):return False
    normalized=normalize(text)
    if not normalized:return False
    # Repeated standalone commands still end the conversation. Extra words do not.
    return any(normalized==' '.join([phrase]*count)
        for phrase in {normalize(p) for p in phrases} if phrase
        for count in range(1,5))
