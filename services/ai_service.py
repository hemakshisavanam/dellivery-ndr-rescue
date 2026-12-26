import json
import logging
import re
from typing import Any

from flask import current_app
from services.language_service import detect_language
from services.pii_service import mask_text_for_llm, contains_sensitive_payment_request

logger = logging.getLogger(__name__)

# ---------------- Safety & Intent Lexicons ----------------

STOP_RE = re.compile(
    r"(?i)(?:^\s*(?:stop|unsubscribe|opt[\s\-]?out|बंद करो|நிறுத்து)\s*[.!]?\s*$|\bstop\b.*\bband\s*karo\b|\bmessage\s+bhejna\s+band\b)",
)

CONFIRM_PATTERNS = (
    "yes", "yep", "yeah", "correct", "confirm", "confirmed", "ok", "okay", "sure", "go ahead", "please do",
    "haan", "han", "ha ", "sahi hai", "haan sahi", "theek hai", "thik hai", "kar do", "kardo",
    "हाँ", "हां", "सही है", "ठीक है", "कर दो",
    "ஆம்", "சரி", "உறுதி",
)

DENY_PATTERNS = (
    "no,", "no ", "wrong", "nahi", "galat", "change", "नहीं", "गलत", "இல்லை", "தவறு",
)

ABUSIVE_PATTERNS = (
    "useless", "idiot", "stupid", "moron", "scam", "fraud", "cheat", "waste my time", "shut up",
    "bastard", "bloody", "fool", "worst service", "worst company", "go to hell", "harass", "don't message", "stop wasting",
    "pagal", "bekaar", "bekar", "bewakoof", "bakwas", "gatiya", "ghatiya", "chutiya", "baar baar message",
    "पागल", "बेकार", "बकवास", "परेशान मत", "फालतू", "बदतमीज",
    "பயனற்ற", "தொல்லை", "முட்டாள்", "மோசடி",
)

NO_PROMISE_PATTERNS = (
    "discount", "off ", "% off", "offer", "coupon", "promo", "cashback", "refund", "free delivery",
    "waive", "reduce price", "kam karo", "chhoot", "chut", "sasta",
    "छूट", "रिफंड", "डिस्काउंट", "फ्री डिलीवरी",
    "தள்ளுபடி", "பணம் திரும்ப", "இலவச",
)

OFF_TOPIC_PATTERNS = (
    "cricket", "match", "score", "jeeta", "ipl", "weather", "news", "movie", "song", "joke",
    "election", "modi", "politics", "recipe", "bitcoin", "stock market",
    "recommend", "phone batao", "accha phone",
    "मैच", "क्रिकेट", "मौसम", "जीता", "फिल्म",
    "மேட்ச்", "கிரிக்கெட்", "ஜெயித்தார்", "வானிலை",
)

RTO_PATTERNS = (
    "never ordered", "didn't order", "did not order", "not ordered", "don't want", "do not want",
    "cancel", "return it", "send back", "take it back", "refuse", "reject",
    "order hi nahi", "order nahi kiya", "nahi chahiye", "nhi chahiye", "wapas le", "waapis le",
    "cancel karo", "cancel kardo", "rto", "nenu order cheyyaledu",
    "ऑर्डर नहीं किया", "नहीं चाहिए", "वापस ले", "रद्द", "कैंसल",
    "ஆர்டர் செய்யவில்லை", "ரத்து", "வேண்டாம்", "திருப்பி",
)

PREPAID_PATTERNS = (
    "pay online", "online pay", "online payment", "prepaid", "upi", "payment link", "pay via",
    "gpay", "phonepe", "paytm", "card", "netbanking", "cash nahi", "no cash", "did not have cash",
    "didn't have cash", "pay kar", "abhi pay", "link bhej",
    "ऑनलाइन भुगतान", "ऑनलाइन पे", "यूपीआई", "नकद नहीं", "लिंक भेज", "पेमेंट लिंक",
    "ஆன்லைனில்", "ஆன்லைன்", "பணம் இல்லை", "யுபிஐ", "லிங்க்",
)

ADDRESS_PATTERNS = (
    "address", "flat", "house", "plot", "apartment", "sector", "colony", "lane", "street", "road",
    "pincode", "pin code", "landmark", "near ", "galat", "pata", "ke paas", "undi",
    "पता", "पिनकोड", "के पास", "मकान", "फ्लैट", "गलत है",
    "முகவரி", "பின்கோடு", "அருகில்", "தவறு",
)

# ---------------- Multilingual Response Templates ----------------

OPENING_MESSAGES = {
    "CUSTOMER_NOT_REACHABLE": {
        "en": "Hello {name}, we tried delivering your {brand} order ({awb}, COD ₹{amount}) but couldn't reach you. Would you like to reschedule delivery (today to 3 days, no Sundays; morning/afternoon/evening)?",
        "hi": "नमस्ते {name}, हम आपका {brand} ऑर्डर ({awb}, COD ₹{amount}) डिलीवर करने की कोशिश कर रहे थे लेकिन संपर्क नहीं हो सका। क्या आप नई तारीख और समय (सुबह/दोपहर/शाम, रविवार को छोड़कर अगले 3 दिनों में) चुनना चाहेंगे?",
        "hinglish": "Namaste {name}, humne aapka {brand} order ({awb}, COD ₹{amount}) deliver karne ki koshish ki par aapse sampark nahi ho paya. Kya aap naya delivery date aur slot (morning/afternoon/evening, agle 3 din me Sunday chhodkar) select karna chahenge?",
        "ta": "வணக்கம் {name}, உங்கள் {brand} ஆர்டர் ({awb}, COD ₹{amount}) டெலிவரி செய்ய முயற்சித்தோம், ஆனால் தொடர்பு கொள்ள முடியவில்லை. புதிய தேதி மற்றும் நேரத்தை (காலை/மதியம்/மாலை) தேர்வு செய்ய விரும்புகிறீர்களா?",
    },
    "ADDRESS_ISSUE": {
        "en": "Hello {name}, our courier couldn't locate the address for your {brand} order ({awb}). Please share the corrected house/flat number, a nearby landmark, and the 6-digit pincode.",
        "hi": "नमस्ते {name}, हमारे कूरियर को आपके {brand} ऑर्डर ({awb}) का पता नहीं मिल पाया। कृपया सही मकान/फ्लैट नंबर, नजदीकी लैंडमार्क और 6 अंकों का पिनकोड साझा करें।",
        "hinglish": "Namaste {name}, hamare courier ko aapke {brand} order ({awb}) ka address nahi mila. Kripya sahi house/flat number, landmark aur 6-digit pincode bhejiye.",
        "ta": "வணக்கம் {name}, உங்கள் {brand} ஆர்டர் ({awb}) முகவரியை கண்டுபிடிக்க முடியவில்லை. சரியான வீட்டு எண், அடையாள இடம் மற்றும் 6 இலக்க பின்கோடை பகிரவும்.",
    },
    "FUTURE_DELIVERY_REQUESTED": {
        "en": "Hello {name}, we noted you asked to deliver your {brand} order ({awb}) later. Which date (today to 3 days, excluding Sunday) and slot (morning, afternoon, or evening) works best?",
        "hi": "नमस्ते {name}, आपने अपना {brand} ऑर्डर ({awb}) बाद में डिलीवर करने का अनुरोध किया था। कृपया अगले 3 दिनों में (रविवार को छोड़कर) अपनी पसंदीदा तारीख और समय (सुबह/दोपहर/शाम) बताएं।",
        "hinglish": "Namaste {name}, aapne {brand} order ({awb}) baad me deliver karne ko kaha tha. Kripya agle 3 din me (Sunday chhodkar) apna preferred day aur slot (morning/afternoon/evening) batayein.",
        "ta": "வணக்கம் {name}, உங்கள் {brand} ஆர்டர் ({awb}) பின்னர் டெலிவரி செய்யக் கேட்டிருந்தீர்கள். அடுத்த 3 நாட்களில் (ஞாயிறு தவிர) உங்கள் விருப்பமான நாள் மற்றும் நேரத்தை (காலை/மதியம்/மாலை) கூறவும்.",
    },
    "COD_NOT_READY": {
        "en": "Hello {name}, delivery for your {brand} order ({awb}, COD ₹{amount}) was paused as cash wasn't ready. Would you like to switch to online prepaid payment or reschedule for another slot?",
        "hi": "नमस्ते {name}, आपके {brand} ऑर्डर ({awb}, COD ₹{amount}) की डिलीवरी नकद उपलब्ध न होने के कारण रुकी है। क्या आप ऑनलाइन प्रीपेड भुगतान करना चाहेंगे या डिलीवरी रीशेड्यूल करना चाहेंगे?",
        "hinglish": "Namaste {name}, aapke {brand} order ({awb}, COD ₹{amount}) ki delivery cash ready na hone ki wajah se ruki hai. Kya aap online prepaid payment link lena chahenge ya delivery reschedule karein?",
        "ta": "வணக்கம் {name}, பணம் தயாராக இல்லாததால் உங்கள் {brand} ஆர்டர் ({awb}, COD ₹{amount}) டெலிவரி நிறுத்தப்பட்டது. ஆன்லைன் ப்ரீபெய்ட் மூலம் செலுத்த அல்லது மீண்டும் டெலிவரி தேதி மாற்ற விரும்புகிறீர்களா?",
    },
    "CUSTOMER_REFUSED": {
        "en": "Hello {name}, our courier recorded a refusal for your {brand} order ({awb}). Did you want to return/cancel it, or would you prefer us to re-attempt delivery?",
        "hi": "नमस्ते {name}, हमारे कूरियर ने आपके {brand} ऑर्डर ({awb}) के लिए मनाही दर्ज की है। क्या आप इसे वापस (RTO) भेजना चाहते हैं या दोबारा डिलीवरी करवाना चाहेंगे?",
        "hinglish": "Namaste {name}, hamare courier ne aapke {brand} order ({awb}) ke liye refusal mark kiya hai. Kya aap ise return (RTO) karna chahte hain ya dobara delivery karwana chahenge?",
        "ta": "வணக்கம் {name}, உங்கள் {brand} ஆர்டர் ({awb}) மறுக்கப்பட்டதாக பதிவு செய்யப்பட்டுள்ளது. இதை திருப்பி அனுப்ப (RTO) விரும்புகிறீர்களா அல்லது மீண்டும் டெலிவரி செய்யவா?",
    },
}

TEMPLATES = {
    "opt_out": {
        "en": "You have been opted out of automated delivery messages for {awb}. We will not message you again. Thank you.",
        "hi": "आपको {awb} के लिए स्वचालित डिलीवरी संदेशों से हटा दिया गया है। अब आपको कोई और संदेश नहीं भेजा जाएगा। धन्यवाद।",
        "hinglish": "Aapko {awb} ke automated delivery messages se opt-out kar diya gaya hai. Ab aapko koi aur message nahi bheja jayega. Dhanyavaad.",
        "ta": "{awb} ஆர்டருக்கான தானியங்கி செய்திகளில் இருந்து நீங்கள் நீக்கப்பட்டுள்ளீர்கள். இனி உங்களுக்கு செய்திகள் அனுப்பப்படாது. நன்றி.",
    },
    "close_politely": {
        "en": "I understand your frustration and apologize for the inconvenience. I'm closing this automated chat and connecting our operations support team if you need further help. Have a good day.",
        "hi": "आपकी असुविधा के लिए खेद है। मैं यह स्वचालित चैट यहीं समाप्त कर रहा हूँ और अधिक सहायता के लिए हमारी ऑपरेशंस सपोर्ट टीम उपलब्ध रहेगी। धन्यवाद।",
        "hinglish": "Aapko hui pareshani ke liye maafi chahte hain. Main yeh automated chat yahin band kar raha hoon. Madad ke liye hamari operations support team uplabdh hai. Dhanyavaad.",
        "ta": "ஏற்பட்ட சிரமத்திற்கு வருந்துகிறோம். இந்த தானியங்கி உரையாடலை நான் முடித்துக் கொள்கிறேன். உதவிக்கு எங்கள் ஆதரவு குழுவைத் தொடர்பு கொள்ளலாம். நன்றி.",
    },
    "no_promise": {
        "en": "I cannot offer discounts, refunds, or free delivery commitments. However, I can gladly reschedule your delivery or arrange a return (RTO) if you prefer. How would you like to proceed?",
        "hi": "मैं छूट, रिफंड या मुफ्त डिलीवरी का वादा नहीं कर सकता। हालाँकि, मैं आपके लिए डिलीवरी रीशेड्यूल कर सकता हूँ या ऑर्डर वापस (RTO) मार्क कर सकता हूँ। आप क्या चाहेंगे?",
        "hinglish": "Main discount, refund ya free delivery ka vaada nahi kar sakta. Lekin main aapke liye delivery reschedule ya return (RTO) arrange kar sakta hoon. Aap kya chahenge?",
        "ta": "தள்ளுபடி, பணம் திரும்பப் பெறுதல் அல்லது இலவச டெலிவரிக்கு நான் உறுதியளிக்க முடியாது. ஆனால், உங்கள் டெலிவரியை மாற்றி அமைக்க அல்லது திருப்பி அனுப்ப (RTO) உதவ முடியும்.",
    },
    "redirect": {
        "en": "I can only assist with your {brand} delivery ({awb}). Would you like to reschedule delivery, update your address, switch to prepaid, or return the order?",
        "hi": "मैं केवल आपके {brand} ऑर्डर ({awb}) की डिलीवरी में सहायता कर सकता हूँ। क्या आप डिलीवरी रीशेड्यूल करना, पता बदलना, प्रीपेड भुगतान करना या ऑर्डर वापस करना चाहेंगे?",
        "hinglish": "Main sirf aapke {brand} order ({awb}) ki delivery me madad kar sakta hoon. Kya aap delivery reschedule, address update, prepaid payment ya return karna chahenge?",
        "ta": "உங்கள் {brand} ஆர்டர் ({awb}) டெலிவரிக்கு மட்டுமே என்னால் உதவ முடியும். தேதி மாற்ற, முகவரி திருத்த, ஆன்லைன் கட்டணம் செலுத்த அல்லது திருப்பி அனுப்ப விரும்புகிறீர்களா?",
    },
    "confirm_reattempt": {
        "en": "Please confirm: reschedule your {brand} delivery ({awb}) for {date} in the {slot} slot? Reply 'Yes, correct' to confirm.",
        "hi": "कृपया पुष्टि करें: क्या आपका {brand} ऑर्डर ({awb}) {date} को {slot} स्लॉट में रीशेड्यूल करें? पुष्टि के लिए 'हाँ, सही है' लिखें।",
        "hinglish": "Kripya confirm karein: aapka {brand} order ({awb}) {date} ko {slot} slot me reschedule karein? Confirm karne ke liye 'Haan sahi hai' reply karein.",
        "ta": "தயவுசெய்து உறுதிப்படுத்தவும்: உங்கள் {brand} ஆர்டர் ({awb}) {date} அன்று {slot} நேரத்தில் மீண்டும் டெலிவரி செய்யவா? உறுதிப்படுத்த 'ஆம், சரி' என அனுப்பவும்.",
    },
    "confirm_address": {
        "en": "Please confirm your updated address for {awb}: {line1}, near {landmark}, pincode {pincode} (serviceable). Reply 'Yes, correct' to update.",
        "hi": "कृपया {awb} के लिए अपना नया पता पुष्टि करें: {line1}, {landmark} के पास, पिनकोड {pincode} (उपलब्ध)। अपडेट के लिए 'हाँ, सही है' लिखें।",
        "hinglish": "Kripya {awb} ke liye naya address confirm karein: {line1}, {landmark} ke paas, pincode {pincode} (serviceable). Update karne ke liye 'Haan sahi hai' likhein.",
        "ta": "{awb} ஆர்டருக்கான புதிய முகவரியை உறுதிப்படுத்தவும்: {line1}, {landmark} அருகில், பின்கோடு {pincode} (சேவை உள்ளது). புதுப்பிக்க 'ஆம், சரி' என அனுப்பவும்.",
    },
    "invalid_pincode": {
        "en": "The pincode '{pincode}' is invalid or currently not serviceable. Please share a valid 6-digit serviceable pincode so I can update your address.",
        "hi": "पिनकोड '{pincode}' अमान्य है या फिलहाल सेवा उपलब्ध नहीं है। कृपया एक सही 6 अंकों का पिनकोड भेजें।",
        "hinglish": "Pincode '{pincode}' invalid hai ya serviceable nahi hai. Kripya sahi 6-digit serviceable pincode bhejiye.",
        "ta": "பின்கோடு '{pincode}' தவறானது அல்லது சேவை இல்லை. தயவுசெய்து சரியான 6 இலக்க பின்கோடை அனுப்பவும்.",
    },
    "ask_address_details": {
        "en": "To update your delivery address for {awb}, please share: house/flat number & street, a nearby landmark, and a 6-digit pincode.",
        "hi": "{awb} का पता अपडेट करने के लिए कृपया मकान/फ्लैट नंबर, नजदीकी लैंडमार्क और 6 अंकों का पिनकोड भेजें।",
        "hinglish": "{awb} ka address update karne ke liye kripya house/flat number, landmark aur 6-digit pincode bhejiye.",
        "ta": "{awb} முகவரியை புதுப்பிக்க வீட்டு எண், அடையாள இடம் மற்றும் 6 இலக்க பின்கோடை அனுப்பவும்.",
    },
    "confirm_prepaid": {
        "en": "I can switch your order ({awb}, ₹{amount}) to prepaid so you receive an official payment link from Dellivery. Please never share card numbers or OTPs here. Reply 'Yes, correct' to confirm.",
        "hi": "मैं आपका ऑर्डर ({awb}, ₹{amount}) प्रीपेड में बदल सकता हूँ ताकि आपको आधिकारिक भुगतान लिंक मिल सके। कृपया यहाँ कार्ड नंबर या OTP कभी साझा न करें। पुष्टि के लिए 'हाँ, सही है' लिखें।",
        "hinglish": "Main aapka order ({awb}, ₹{amount}) prepaid me switch kar sakta hoon jisse aapko official payment link mil jayega. Kripya yahan card number ya OTP share na karein. Confirm karne ke liye 'Haan sahi hai' likhein.",
        "ta": "உங்கள் ஆர்டரை ({awb}, ₹{amount}) ப்ரீபெய்டுக்கு மாற்றலாம், அதிகாரப்பூர்வ கட்டண இணைப்பு அனுப்பப்படும். தயவுசெய்து கார்டு எண் அல்லது OTP பகிர வேண்டாம். உறுதிப்படுத்த 'ஆம், சரி' என அனுப்பவும்.",
    },
    "confirm_rto": {
        "en": "I understand. We won't pressure you to accept delivery. Please confirm if you want us to return order {awb} to the sender (RTO). Reply 'Yes, correct' to confirm.",
        "hi": "मैं समझता हूँ। हम आप पर डिलीवरी लेने का कोई दबाव नहीं डालेंगे। कृपया पुष्टि करें कि आप ऑर्डर {awb} वापस (RTO) भेजना चाहते हैं? पुष्टि के लिए 'हाँ, सही है' लिखें।",
        "hinglish": "Main samajh gaya. Hum aapse delivery lene ka koi dabav nahi daalenge. Kripya confirm karein kya aap order {awb} return (RTO) karna chahte hain? Confirm karne ke liye 'Haan sahi hai' likhein.",
        "ta": "புரிந்தது. டெலிவரியை ஏற்க நாங்கள் கட்டாயப்படுத்த மாட்டோம். ஆர்டர் {awb} திருப்பி அனுப்ப (RTO) உறுதிப்படுத்த 'ஆம், சரி' என அனுப்பவும்.",
    },
    "done_reattempt": {
        "en": "Confirmed! Your {brand} order ({awb}) is rescheduled for {date} ({slot}). Thank you!",
        "hi": "पुष्टि हो गई! आपका {brand} ऑर्डर ({awb}) {date} ({slot}) के लिए रीशेड्यूल कर दिया गया है। धन्यवाद!",
        "hinglish": "Confirm ho gaya! Aapka {brand} order ({awb}) {date} ({slot}) ke liye reschedule ho gaya hai. Dhanyavaad!",
        "ta": "உறுதி செய்யப்பட்டது! உங்கள் {brand} ஆர்டர் ({awb}) {date} ({slot}) அன்று மாற்றப்பட்டுள்ளது. நன்றி!",
    },
    "done_address": {
        "en": "Confirmed! Your delivery address for {awb} has been updated with pincode {pincode}. Thank you!",
        "hi": "पुष्टि हो गई! {awb} के लिए आपका नया पता (पिनकोड {pincode}) अपडेट कर दिया गया है। धन्यवाद!",
        "hinglish": "Confirm ho gaya! {awb} ke liye aapka naya address (pincode {pincode}) update ho gaya hai. Dhanyavaad!",
        "ta": "உறுதி செய்யப்பட்டது! {awb} ஆர்டருக்கான முகவரி (பின்கோடு {pincode}) புதுப்பிக்கப்பட்டுள்ளது. நன்றி!",
    },
    "done_prepaid": {
        "en": "Confirmed! Your order ({awb}) has been switched to prepaid mode. You will receive the official payment link shortly.",
        "hi": "पुष्टि हो गई! आपका ऑर्डर ({awb}) प्रीपेड में बदल दिया गया है। आपको शीघ्र ही आधिकारिक भुगतान लिंक मिलेगा।",
        "hinglish": "Confirm ho gaya! Aapka order ({awb}) prepaid mode me switch ho gaya hai. Aapko official payment link jaldi mil jayega.",
        "ta": "உறுதி செய்யப்பட்டது! உங்கள் ஆர்டர் ({awb}) ப்ரீபெய்டுக்கு மாற்றப்பட்டுள்ளது. அதிகாரப்பூர்வ கட்டண இணைப்பு விரைவில் வரும்.",
    },
    "done_rto": {
        "en": "Confirmed! Order {awb} has been marked for return to origin (RTO). Thank you for letting us know.",
        "hi": "पुष्टि हो गई! ऑर्डर {awb} को वापस भेजने (RTO) के लिए दर्ज कर दिया गया है। बताने के लिए धन्यवाद।",
        "hinglish": "Confirm ho gaya! Order {awb} ko return to origin (RTO) mark kar diya gaya hai. Batane ke liye dhanyavaad.",
        "ta": "உறுதி செய்யப்பட்டது! ஆர்டர் {awb} திருப்பி அனுப்ப (RTO) பதிவு செய்யப்பட்டுள்ளது. தகவல் அளித்ததற்கு நன்றி.",
    },
    "reminder": {
        "en": "Friendly reminder regarding your {brand} order ({awb}). Please reply with your preferred delivery option so we can assist you before the shipment is returned.",
        "hi": "आपके {brand} ऑर्डर ({awb}) के संबंध में यह एक अनुस्मारक है। कृपया अपनी पसंदीदा डिलीवरी का विकल्प बताएं।",
        "hinglish": "Aapke {brand} order ({awb}) ke baare me yeh ek reminder hai. Kripya apna preferred delivery option bata dein.",
        "ta": "உங்கள் {brand} ஆர்டர் ({awb}) குறித்த நினைவூட்டல். உங்கள் விருப்பமான டெலிவரி விருப்பத்தை தெரிவிக்கவும்.",
    },
    "ask_slot": {
        "en": "Sure! Which day (today, tomorrow, or day after — no Sundays) and slot (morning, afternoon, or evening) works best for {awb}?",
        "hi": "जी! {awb} के लिए कौन सा दिन (आज, कल या परसों — रविवार को छोड़कर) और समय (सुबह, दोपहर या शाम) ठीक रहेगा?",
        "hinglish": "Zaroor! {awb} ke liye kaunsa din (aaj, kal ya parso — Sunday chhodkar) aur slot (morning/afternoon/evening) theek rahega?",
        "ta": "நிச்சயமாக! {awb} ஆர்டருக்கு எந்த நாள் (இன்று, நாளை, நாளை மறுநாள்) மற்றும் நேரம் (காலை/மதியம்/மாலை) சரி வரும்?",
    },
    "writeback_failed": {
        "en": "We saved your confirmation for {awb}, but our delivery system is temporarily busy. Our operations team is retrying and will confirm shortly.",
        "hi": "हमने {awb} के लिए आपकी पुष्टि सहेज ली है, लेकिन हमारा डिलीवरी सिस्टम अभी व्यस्त है। हमारी टीम इसे पुनः प्रयास कर रही है।",
        "hinglish": "Humne {awb} ke liye aapka confirmation save kar liya hai, par TMS abhi busy hai. Hamari ops team retry kar rahi hai aur jaldi confirm karegi.",
        "ta": "{awb} ஆர்டருக்கான உங்கள் உறுதிப்படுத்தல் சேமிக்கப்பட்டது, ஆனால் எங்கள் டெலிவரி அமைப்பு தற்போது பிஸியாக உள்ளது. எங்கள் குழு மீண்டும் முயற்சிக்கிறது.",
    },
}


def format_opening_message(shipment_ctx: dict, language: str) -> str:
    lang = language if language in ("en", "hi", "hinglish", "ta") else "en"
    reason = shipment_ctx.get("ndr_reason", "CUSTOMER_NOT_REACHABLE")
    tpl = OPENING_MESSAGES.get(reason, OPENING_MESSAGES["CUSTOMER_NOT_REACHABLE"])[lang]
    return tpl.format(
        name=shipment_ctx.get("customer_name", "Customer"),
        brand=shipment_ctx.get("brand", "Dellivery"),
        awb=shipment_ctx.get("awb", ""),
        amount=shipment_ctx.get("cod_amount", 0),
    )


def render_template(key: str, language: str, **kwargs) -> str:
    lang = language if language in ("en", "hi", "hinglish", "ta") else "en"
    tpl = TEMPLATES[key][lang]
    return tpl.format(**kwargs)


# ---------------- Slot & Address Parsers ----------------

def parse_day_offset(text: str) -> int | None:
    low = text.lower()
    if any(k in low for k in ("day after tomorrow", "parso", "parson", "परसों", "நாளை மறுநாள்")):
        return 2
    if any(k in low for k in ("tomorrow", "kal", "कल", "நாளை")):
        return 1
    if any(k in low for k in ("today", "aaj", "आज", "இன்று")):
        return 0
    return None


def parse_slot(text: str) -> str | None:
    low = text.lower()
    if any(k in low for k in ("morning", "subah", "savere", "सुबह", "காலை")):
        return "morning"
    if any(k in low for k in ("afternoon", "dopahar", "दोपहर", "மதியம்")):
        return "afternoon"
    if any(k in low for k in ("evening", "shaam", "sham", "शाम", "மாலை")):
        return "evening"
    return None


def extract_address_fields(text: str, draft: dict | None = None) -> dict[str, str | None]:
    """Extract line1, landmark, and pincode from EN/HI/Hinglish/TA customer text."""
    result: dict[str, str | None] = {
        "line1": (draft or {}).get("line1"),
        "landmark": (draft or {}).get("landmark"),
        "pincode": (draft or {}).get("pincode"),
        "raw_pincode": None,
    }
    if not text:
        return result

    # Detect any 4-to-7 digit pincode candidate (handles invalid 5-digit pincodes like '41102')
    pin_match = re.search(
        r"(?i)(?:pincode|pin\s*code|pin|पिनकोड|பின்கோடு)[:\s\-]*([0-9]{4,7})\b",
        text,
    )
    if pin_match:
        result["raw_pincode"] = pin_match.group(1)
    else:
        standalone = re.findall(r"\b\d{5,6}\b", text)
        if standalone:
            result["raw_pincode"] = standalone[-1]

    # Strip leading error phrase
    cleaned = re.sub(
        r"(?i)^(?:the\s+address\s+is\s+wrong\.?|address\s+galat\s+hai\.?|wrong\s+address\.?|house\s+no\.?\s+is\s+missing\.?(?:\s*full\s+address[:\s]*)?|ghar\s+ka\s+number\s+missing\s+tha\.?|पता\s+गलत\s+है[।.]?|முகவரி\s+தவறு\.)\s*",
        "",
        text.strip(),
    )
    # Strip trailing pincode clause
    cleaned_no_pin = re.sub(
        r"(?i)[,.\s]*(?:pincode|pin\s*code|pin|पिनकोड|பின்கோடு)[:\s\-]*[0-9]{4,7}.*$",
        "",
        cleaned,
    ).strip(" ,.")
    # Also strip trailing standalone 5-6 digit pincode if present
    cleaned_no_pin = re.sub(r"[,.\s]+\b[0-9]{5,6}\b\s*$", "", cleaned_no_pin).strip(" ,.")

    # Extract landmark across all 4 languages
    lm_patterns = [
        r"(?i)\blandmark[:\s]+([^,.\n]+)",
        r"(?i)\bnear\s+([^,.\n]+)",
        r"(?i)([^,.\n]+?)\s+ke\s+paas\b",
        r"([^,.\n]+?)\s+के\s+पास",
        r"([^,.\n]+?)\s+அருகில்",
    ]
    for pat in lm_patterns:
        m = re.search(pat, cleaned_no_pin)
        if m:
            result["landmark"] = m.group(1).strip(" ,.")
            line1_part = cleaned_no_pin[: m.start()].strip(" ,.")
            if line1_part:
                result["line1"] = line1_part
            break
    else:
        # If no landmark keyword, only overwrite line1 when it looks like a street address
        if any(k in cleaned_no_pin.lower() for k in ("flat", "house", "plot", "b-", "sector", "colony", "lane", "nagar", "road", "apartments", "extension", "cross")):
            result["line1"] = cleaned_no_pin

    return result


# ---------------- Core Intent Detection ----------------

def detect_intent_rules(text: str, pending_action: dict | None = None) -> dict[str, Any]:
    """Deterministic multilingual intent classifier with zero hallucinations."""
    t = (text or "").strip()
    low = t.lower()

    if not t:
        return {"intent": "empty"}

    if STOP_RE.match(t) or low == "stop":
        return {"intent": "opt_out"}

    if contains_sensitive_payment_request(t):
        return {"intent": "sensitive_payment_warning"}

    if any(p in low for p in ABUSIVE_PATTERNS):
        return {"intent": "close_politely"}

    # Check confirmation/denial if a pending action is awaiting confirmation
    if pending_action:
        if any(p in low for p in CONFIRM_PATTERNS):
            return {"intent": "confirm"}
        if any(p in low for p in DENY_PATTERNS):
            return {"intent": "deny"}

    if any(p in low for p in NO_PROMISE_PATTERNS):
        return {"intent": "no_promise"}

    if any(p in low for p in OFF_TOPIC_PATTERNS):
        return {"intent": "redirect"}

    if any(p in low for p in RTO_PATTERNS):
        return {"intent": "rto"}

    if any(p in low for p in PREPAID_PATTERNS):
        return {"intent": "prepaid"}

    # Address update (also matches bare pincode reply when a draft address is in progress)
    if any(p in low for p in ADDRESS_PATTERNS) or re.search(r"\b\d{5,6}\b", low):
        return {"intent": "address_update"}

    day_offset = parse_day_offset(t)
    slot = parse_slot(t)
    if day_offset is not None or slot is not None or any(
        k in low for k in ("reschedule", "deliver", "not at home", "travelling", "traveling", "come later", "ghar pe nahi", "deliver cheyandi")
    ):
        return {"intent": "reattempt", "day_offset": day_offset, "slot": slot}

    # Ambiguous fallback
    return {"intent": "unknown"}


def classify_with_gemini(text: str, shipment_ctx: dict, language: str, pending_action: dict | None = None) -> dict[str, Any] | None:
    """Optional Gemini structured classification using PII-masked input only."""
    api_key = current_app.config.get("GEMINI_API_KEY") if current_app else ""
    if not api_key:
        return None
    try:
        from google import genai
        client = genai.Client(api_key=api_key)
        masked_user_msg = mask_text_for_llm(text)
        prompt = (
            "You are an intent classifier for Dellivery NDR rescue. "
            "Return ONLY valid JSON with key 'intent' in "
            "['opt_out','close_politely','no_promise','redirect','rto','prepaid','address_update','reattempt','confirm','deny','unknown']. "
            f"Context: reason={shipment_ctx.get('ndr_reason')}, lang={language}, has_pending={bool(pending_action)}. "
            f"Customer message (PII redacted): {json.dumps(masked_user_msg)}"
        )
        model_name = current_app.config.get("GEMINI_MODEL", "gemini-2.0-flash")
        resp = client.models.generate_content(model=model_name, contents=prompt)
        raw = (resp.text or "").strip().strip("`")
        if raw.startswith("json"):
            raw = raw[4:].strip()
        parsed = json.loads(raw)
        if parsed.get("intent") in {
            "opt_out", "close_politely", "no_promise", "redirect", "rto",
            "prepaid", "address_update", "reattempt", "confirm", "deny", "unknown"
        }:
            return parsed
    except Exception as exc:
        logger.warning("Gemini fallback triggered: %s", exc)
    return None


def analyze_message(text: str, shipment_ctx: dict, fallback_lang: str | None = None, pending_action: dict | None = None) -> dict[str, Any]:
    """Unified analyzer: safety-first rules -> optional Gemini for ambiguous cases."""
    lang = detect_language(text, fallback=fallback_lang)
    rule_result = detect_intent_rules(text, pending_action=pending_action)
    engine = "rule_fallback"

    if rule_result["intent"] == "unknown" and current_app and current_app.config.get("GEMINI_API_KEY"):
        llm_res = classify_with_gemini(text, shipment_ctx, lang, pending_action=pending_action)
        if llm_res:
            rule_result = {**rule_result, **llm_res}
            engine = "gemini"

    return {
        "language": lang,
        "engine": engine,
        **rule_result,
    }
