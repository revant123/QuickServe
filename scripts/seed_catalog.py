"""The all-India demo catalogue: store owners, stores and menus.

Every state and union territory has at least one city with stores, each store
in a real locality with a real pincode (its location comes from the pincodes
table, which has checked coordinates for these localities). All store and
owner names are invented: any resemblance to a real business is unintended.

Menus are built from regional templates, so a Bengali kitchen in Kolkata and
one in Gariahat share dishes the way real chains and regional menus do, with
a few store-specific additions. Every dish has a category from
app/modules/menu/categories.py; together the catalogue covers all of them.

Ownership mirrors Store Manager Management: each store's PRIMARY manager is its
regional owner; the demo owner (owner@quickserve.dev) is an ADDITIONAL manager
of every store, so whoever is trying the live demo can accept orders anywhere.
"""

import random
import secrets
from decimal import Decimal

from sqlalchemy import select

from app.core.config import get_settings
from app.core.security import hash_password
from app.database.session import transaction
from app.modules.locations.model import Pincode
from app.modules.menu import cache as menu_cache
from app.modules.menu.model import MenuItem
from app.modules.menu.schema import MenuItemCreate
from app.modules.menu.service import create_menu_item
from app.modules.restaurants.model import Restaurant
from app.modules.stores.service import give_store
from app.modules.users.model import Role, User

PARTNER_DOMAIN = "partners.quickserve.dev"
PUBLIC_PASSWORD_ENVIRONMENTS = ("local", "test", "ci")

# (dish, description, price, veg, category, stock); stock None = made to order.
Dish = tuple[str, str, str, bool, str, int | None]

MENUS: dict[str, list[Dish]] = {
    "punjabi": [
        ("Paneer Tikka", "Char-grilled cottage cheese, mint chutney", "280.00", True, "Starters", 30),
        ("Dal Makhani", "Black lentils simmered overnight with butter", "260.00", True, "Main Course", 40),
        ("Butter Chicken", "Tandoori chicken in a tomato-butter gravy", "380.00", False, "Main Course", 30),
        (
            "Sarson da Saag with Makki di Roti",
            "Mustard greens, maize flatbread, white butter",
            "290.00",
            True,
            "Thalis & Combos",
            20,
        ),
        ("Amritsari Kulcha", "Stuffed potato kulcha with chole", "220.00", True, "Breads", 40),
        ("Garlic Naan", "", "70.00", True, "Breads", None),
        ("Jeera Rice", "", "160.00", True, "Rice & Biryani", None),
        ("Phirni", "Chilled ground-rice pudding in a clay pot", "120.00", True, "Desserts & Sweets", 30),
        ("Sweet Lassi", "Thick churned yoghurt, malai on top", "90.00", True, "Beverages", None),
    ],
    "awadhi": [
        (
            "Galouti Kebab",
            "Melt-in-the-mouth minced mutton kebabs, ulte tawe ka paratha",
            "360.00",
            False,
            "Starters",
            25,
        ),
        ("Lucknowi Mutton Biryani", "Dum-cooked, fragrant and mild", "420.00", False, "Rice & Biryani", 30),
        ("Subz Dum Biryani", "Seasonal vegetables, saffron, fried onions", "290.00", True, "Rice & Biryani", 30),
        ("Nihari", "Slow-cooked mutton shank stew", "390.00", False, "Main Course", 20),
        ("Paneer Pasanda", "Stuffed paneer in a cashew gravy", "300.00", True, "Main Course", 25),
        ("Sheermal", "Saffron-scented sweet flatbread", "60.00", True, "Breads", 50),
        ("Shahi Tukda", "Fried bread in reduced milk, pistachios", "150.00", True, "Desserts & Sweets", 25),
        ("Kulfi", "Malai kulfi on a stick", "90.00", True, "Desserts & Sweets", 60),
    ],
    "hyderabadi": [
        ("Chicken Dum Biryani", "Kachchi-style, with mirchi ka salan and raita", "340.00", False, "Rice & Biryani", 50),
        ("Mutton Dum Biryani", "", "420.00", False, "Rice & Biryani", 40),
        ("Veg Dum Biryani", "", "260.00", True, "Rice & Biryani", 40),
        ("Chicken 65", "Spicy fried chicken, curry leaves", "260.00", False, "Starters", 40),
        ("Mirchi ka Salan", "Green chillies in a peanut-sesame gravy", "160.00", True, "Main Course", 30),
        ("Double ka Meetha", "Bread pudding with dry fruits", "130.00", True, "Desserts & Sweets", 30),
        ("Irani Chai", "", "40.00", True, "Beverages", None),
        ("Osmania Biscuits", "Six butter biscuits", "60.00", True, "Bakery & Cakes", 80),
    ],
    "udupi": [
        ("Masala Dosa", "With sambar and coconut chutney", "140.00", True, "Breakfast", None),
        ("Idli Vada", "Two idlis, one medu vada", "110.00", True, "Breakfast", 60),
        ("Rava Dosa", "Crisp semolina dosa with onions", "150.00", True, "Breakfast", None),
        ("Ven Pongal", "Rice and moong dal with pepper and ghee", "120.00", True, "Breakfast", 40),
        ("Bisi Bele Bath", "Spiced rice, lentils and vegetables", "150.00", True, "Rice & Biryani", 30),
        (
            "South Indian Meals",
            "Rice, sambar, rasam, two poriyal, curd, payasam",
            "220.00",
            True,
            "Thalis & Combos",
            30,
        ),
        ("Kesari Bath", "Semolina halwa with saffron", "70.00", True, "Desserts & Sweets", 40),
        ("Filter Coffee", "", "50.00", True, "Beverages", None),
    ],
    "chettinad": [
        ("Chettinad Chicken", "Peppery, roasted-spice gravy", "340.00", False, "Main Course", 30),
        ("Mutton Sukka", "Dry-roasted mutton, black pepper", "380.00", False, "Starters", 20),
        ("Kothu Parotta", "Shredded parotta with egg and salna", "190.00", False, "Street Food & Snacks", 30),
        ("Veg Kothu Parotta", "", "170.00", True, "Street Food & Snacks", 30),
        ("Kozhi Biryani", "Seeraga samba rice, Dindigul style", "320.00", False, "Rice & Biryani", 30),
        ("Kaara Kuzhambu with Rice", "Tangy tamarind curry", "180.00", True, "Thalis & Combos", 30),
        ("Paruthi Paal", "Sweet cottonseed milk", "80.00", True, "Beverages", None),
        ("Elaneer Payasam", "Tender-coconut kheer", "120.00", True, "Desserts & Sweets", 25),
    ],
    "kerala": [
        ("Appam with Vegetable Stew", "Lacy rice hoppers, coconut-milk stew", "180.00", True, "Breakfast", 40),
        ("Puttu Kadala", "Steamed rice cylinders, black chickpea curry", "140.00", True, "Breakfast", 40),
        ("Kerala Parotta", "Two flaky layered parottas", "60.00", True, "Breads", None),
        ("Chicken Roast", "Kerala style, onions and pepper", "320.00", False, "Main Course", 30),
        ("Karimeen Pollichathu", "Pearl spot fish in banana leaf", "460.00", False, "Main Course", 15),
        (
            "Kerala Sadya",
            "Matta rice, sambar, avial, thoran, olan, payasam on a leaf",
            "320.00",
            True,
            "Thalis & Combos",
            25,
        ),
        ("Pazham Pori", "Ripe-banana fritters", "60.00", True, "Street Food & Snacks", 50),
        ("Ada Pradhaman", "Rice flakes in jaggery and coconut milk", "120.00", True, "Desserts & Sweets", 25),
    ],
    "andhra": [
        ("Andhra Meals", "Rice, pappu, gongura pachadi, rasam, curd", "240.00", True, "Thalis & Combos", 30),
        ("Gongura Mutton", "Mutton cooked with sorrel leaves", "420.00", False, "Main Course", 20),
        ("Pesarattu Upma", "Green-gram dosa with upma inside", "130.00", True, "Breakfast", None),
        ("Royyala Iguru", "Dry-roasted prawns, Andhra spices", "420.00", False, "Starters", 20),
        ("Guntur Chilli Chicken", "", "300.00", False, "Starters", 30),
        ("Pulihora", "Tamarind rice", "140.00", True, "Rice & Biryani", 40),
        ("Bobbatlu", "Sweet lentil-stuffed flatbread", "90.00", True, "Desserts & Sweets", 30),
        ("Majjiga", "Spiced buttermilk", "50.00", True, "Beverages", None),
    ],
    "bengali": [
        ("Kosha Mangsho", "Slow-cooked mutton, dark and rich", "420.00", False, "Main Course", 25),
        ("Shorshe Ilish", "Hilsa in mustard sauce", "520.00", False, "Main Course", 15),
        ("Luchi Aloor Dom", "Puffed bread, spiced baby potatoes", "160.00", True, "Breakfast", 40),
        ("Kolkata Chicken Biryani", "With potato and egg", "320.00", False, "Rice & Biryani", 40),
        ("Fish Fry", "Bhetki crumb-fried, kasundi", "220.00", False, "Starters", 30),
        ("Chicken Kathi Roll", "Egg paratha, onions, green chilli", "170.00", False, "Street Food & Snacks", 50),
        ("Bengali Veg Thali", "Rice, shukto, dal, begun bhaja, chutney", "260.00", True, "Thalis & Combos", 30),
        ("Mishti Doi", "Caramelised sweet yoghurt", "70.00", True, "Desserts & Sweets", 60),
        ("Rosogolla", "Two spongy chhena balls in syrup", "60.00", True, "Desserts & Sweets", 80),
    ],
    "odia": [
        ("Dalma with Rice", "Lentils and vegetables, roasted cumin", "180.00", True, "Thalis & Combos", 30),
        ("Machha Besara", "Fish in mustard paste", "320.00", False, "Main Course", 20),
        ("Chhena Poda", "Baked caramelised cottage-cheese cake", "120.00", True, "Desserts & Sweets", 30),
        ("Dahi Bara Aloo Dum", "Cuttack's street-side favourite", "110.00", True, "Street Food & Snacks", 40),
        ("Pakhala Bhata Thali", "Fermented rice, badi chura, saga", "200.00", True, "Thalis & Combos", 25),
        ("Rasabali", "Fried chhena patties in thickened milk", "100.00", True, "Desserts & Sweets", 30),
    ],
    "bihari": [
        (
            "Litti Chokha",
            "Sattu-stuffed baked wheat balls, smoky aubergine mash",
            "160.00",
            True,
            "Street Food & Snacks",
            50,
        ),
        ("Champaran Mutton", "Slow-cooked in a sealed clay handi", "460.00", False, "Main Course", 20),
        ("Sattu Paratha", "Two parathas with pickle and curd", "140.00", True, "Breakfast", 40),
        ("Dal Pitha", "Steamed rice dumplings with lentils", "120.00", True, "Breakfast", 30),
        ("Thekua", "Six jaggery-wheat cookies", "90.00", True, "Bakery & Cakes", 60),
        ("Sattu Sharbat", "Roasted-gram cooler", "60.00", True, "Beverages", None),
    ],
    "maharashtrian": [
        ("Vada Pav", "Two, with dry garlic chutney", "60.00", True, "Street Food & Snacks", 100),
        ("Misal Pav", "Spicy sprouts curry, farsan, pav", "140.00", True, "Breakfast", 50),
        ("Pav Bhaji", "Butter pav, mashed vegetable curry", "170.00", True, "Street Food & Snacks", 50),
        ("Sabudana Khichdi", "Sago, peanuts, green chilli", "120.00", True, "Breakfast", 40),
        ("Kolhapuri Chicken", "Fiery red rassa", "340.00", False, "Main Course", 25),
        ("Puran Poli", "Sweet lentil flatbread with ghee", "100.00", True, "Desserts & Sweets", 40),
        (
            "Maharashtrian Thali",
            "Varan bhaat, bhaji, amti, chapati, koshimbir, shrikhand",
            "280.00",
            True,
            "Thalis & Combos",
            30,
        ),
        ("Kokum Sharbat", "", "60.00", True, "Beverages", None),
    ],
    "parsi": [
        ("Mutton Dhansak", "Lentil-vegetable gravy with mutton, brown rice", "420.00", False, "Main Course", 20),
        ("Salli Boti", "Sweet-sour mutton, potato straws", "400.00", False, "Main Course", 20),
        ("Patra ni Machhi", "Pomfret steamed in banana leaf with green chutney", "460.00", False, "Main Course", 15),
        ("Akuri on Toast", "Spiced scrambled eggs", "180.00", False, "Breakfast", 30),
        ("Berry Pulao", "Rice with barberries and fried onions", "320.00", True, "Rice & Biryani", 20),
        ("Lagan nu Custard", "Baked wedding custard", "140.00", True, "Desserts & Sweets", 25),
        ("Raspberry Soda", "", "70.00", True, "Beverages", None),
    ],
    "goan": [
        ("Goan Fish Curry Rice", "Coconut-kokum curry, red rice", "340.00", False, "Thalis & Combos", 25),
        ("Prawn Balchão", "Tangy, spicy prawn pickle-curry", "420.00", False, "Main Course", 20),
        ("Chicken Xacuti", "Roasted coconut and poppy-seed gravy", "360.00", False, "Main Course", 25),
        ("Mushroom Xacuti", "", "280.00", True, "Main Course", 25),
        ("Rava Fried Kingfish", "", "440.00", False, "Starters", 20),
        ("Poi", "Two Goan wheat breads", "40.00", True, "Breads", 60),
        ("Bebinca", "Layered coconut-egg cake", "160.00", False, "Desserts & Sweets", 25),
        ("Kokum Kadi", "Cooling kokum and coconut milk", "70.00", True, "Beverages", None),
    ],
    "gujarati": [
        ("Gujarati Thali", "Dal, kadhi, two shaak, rotli, rice, farsan, sweet", "320.00", True, "Thalis & Combos", 30),
        ("Khaman Dhokla", "Steamed gram-flour cake, green chutney", "110.00", True, "Street Food & Snacks", 60),
        ("Khandvi", "Gram-flour rolls with mustard tempering", "130.00", True, "Street Food & Snacks", 40),
        ("Surti Locho", "Soft steamed gram-flour, sev and butter", "120.00", True, "Breakfast", 40),
        ("Undhiyu with Puri", "Winter vegetables slow-cooked, four puris", "260.00", True, "Main Course", 25),
        ("Methi Thepla", "Four fenugreek flatbreads with pickle", "110.00", True, "Breads", None),
        ("Shrikhand", "Saffron-cardamom hung curd", "100.00", True, "Desserts & Sweets", 40),
        ("Chaas", "Spiced buttermilk", "40.00", True, "Beverages", None),
    ],
    "rajasthani": [
        ("Dal Baati Churma", "Baked wheat baatis, panchmel dal, sweet churma", "260.00", True, "Thalis & Combos", 40),
        ("Laal Maas", "Mutton in a fiery red chilli gravy", "420.00", False, "Main Course", 20),
        ("Gatte ki Sabzi", "Gram-flour dumplings in a yoghurt curry", "220.00", True, "Main Course", 30),
        ("Pyaaz Kachori", "Two, with tamarind chutney", "80.00", True, "Street Food & Snacks", 80),
        ("Mirchi Bada", "Stuffed chilli fritters", "70.00", True, "Street Food & Snacks", 60),
        ("Bajre ki Roti", "Two millet flatbreads with garlic chutney", "70.00", True, "Breads", None),
        ("Ghevar", "Honeycomb disc with rabri", "160.00", True, "Desserts & Sweets", 25),
        ("Makhaniya Lassi", "", "90.00", True, "Beverages", None),
    ],
    "kashmiri": [
        ("Rogan Josh", "Mutton in Kashmiri chilli and fennel", "440.00", False, "Main Course", 20),
        ("Yakhni", "Mutton in a yoghurt and fennel gravy", "420.00", False, "Main Course", 20),
        ("Gushtaba", "Pounded mutton balls in yoghurt", "480.00", False, "Main Course", 15),
        ("Kashmiri Dum Aloo", "", "260.00", True, "Main Course", 25),
        ("Nadru Monje", "Crisp lotus-stem fritters", "180.00", True, "Starters", 30),
        ("Kashmiri Pulao", "Rice with dry fruits and saffron", "260.00", True, "Rice & Biryani", 25),
        ("Phirni", "Rose and cardamom", "120.00", True, "Desserts & Sweets", 30),
        ("Kahwa", "Green tea with saffron and almonds", "80.00", True, "Beverages", None),
    ],
    "pahadi": [
        ("Siddu", "Steamed wheat buns stuffed with poppy seeds, ghee", "160.00", True, "Breakfast", 30),
        ("Chha Gosht", "Mutton in a gram-flour and buttermilk gravy", "420.00", False, "Main Course", 20),
        ("Madra", "Chickpeas in a yoghurt gravy", "220.00", True, "Main Course", 25),
        ("Aloo ke Gutke", "Uttarakhand-style spiced potatoes", "160.00", True, "Street Food & Snacks", 40),
        ("Kafuli with Rice", "Spinach and fenugreek in a thick gravy", "220.00", True, "Thalis & Combos", 25),
        ("Bal Mithai", "Almora's roasted-khoya sweet", "120.00", True, "Desserts & Sweets", 40),
        ("Buransh Sharbat", "Rhododendron-flower cooler", "70.00", True, "Beverages", None),
    ],
    "ladakhi": [
        ("Skyu", "Hand-rolled pasta in a vegetable stew", "220.00", True, "Main Course", 25),
        ("Chicken Thukpa", "Noodle soup", "220.00", False, "Soups & Salads", 30),
        ("Veg Thukpa", "", "180.00", True, "Soups & Salads", 30),
        ("Mutton Momos", "Eight pieces", "220.00", False, "Chinese & Asian", 40),
        ("Tingmo with Shapta", "Steamed bread, stir-fried meat", "300.00", False, "Main Course", 20),
        ("Khambir with Apricot Jam", "Ladakhi wholewheat bread", "120.00", True, "Bakery & Cakes", 30),
        ("Butter Tea", "Gur gur cha", "60.00", True, "Beverages", None),
    ],
    "assamese": [
        ("Assamese Thali", "Rice, dal, aloo pitika, khar, saag, pickle", "330.00", True, "Thalis & Combos", 30),
        ("Masor Tenga", "Light, tangy fish curry", "360.00", False, "Main Course", 20),
        ("Duck with Ash Gourd", "Slow-cooked, black pepper", "460.00", False, "Main Course", 15),
        ("Pitha Platter", "Til pitha and narikol laru", "140.00", True, "Desserts & Sweets", 30),
        ("Assam Tea", "", "40.00", True, "Beverages", None),
    ],
    "naga": [
        ("Smoked Pork with Bamboo Shoot", "With raja mirchi", "420.00", False, "Main Course", 20),
        ("Axone Chicken", "Fermented soybean, earthy and bold", "380.00", False, "Main Course", 20),
        ("Galho", "Naga rice porridge with vegetables", "200.00", True, "Rice & Biryani", 25),
        ("Veg Momos", "Eight pieces, tomato chutney", "150.00", True, "Chinese & Asian", 60),
    ],
    "khasi": [
        ("Jadoh", "Red rice cooked with pork", "300.00", False, "Rice & Biryani", 25),
        ("Dohneiiong", "Pork in black sesame", "380.00", False, "Main Course", 20),
        ("Tungrymbai with Rice", "Fermented soybean, vegetarian", "220.00", True, "Thalis & Combos", 20),
        ("Pumaloi", "Steamed rice cake", "80.00", True, "Breakfast", 30),
    ],
    "manipuri": [
        ("Eromba with Rice", "Mashed vegetables, fermented fish, king chilli", "260.00", False, "Thalis & Combos", 20),
        ("Singju", "Crunchy cabbage-lotus stem salad", "160.00", True, "Soups & Salads", 25),
        ("Chak-hao Kheer", "Black-rice pudding", "140.00", True, "Desserts & Sweets", 25),
        ("Chamthong", "Clear vegetable stew", "180.00", True, "Soups & Salads", 25),
    ],
    "mizo": [
        ("Bai", "Vegetables and bamboo shoot stew", "200.00", True, "Main Course", 25),
        ("Vawksa Rep", "Smoked pork with mustard greens", "380.00", False, "Main Course", 20),
        ("Sawhchiar", "Rice and chicken porridge", "220.00", False, "Rice & Biryani", 25),
    ],
    "tripuri": [
        ("Mui Borok Thali", "Rice, berma chutney, bamboo-shoot curry", "280.00", False, "Thalis & Combos", 20),
        ("Chakhwi", "Bamboo shoot and pork", "360.00", False, "Main Course", 20),
        ("Wahan Mosdeng", "Pork salad with chilli and onion", "320.00", False, "Starters", 20),
    ],
    "arunachali": [
        ("Thukpa", "Hearty noodle soup", "200.00", False, "Soups & Salads", 25),
        ("Pika Pila with Rice", "Bamboo-shoot pickle, steamed rice, greens", "220.00", True, "Thalis & Combos", 20),
        ("Zan", "Millet porridge with vegetables", "180.00", True, "Breakfast", 20),
    ],
    "sikkimese": [
        ("Pork Momos", "Eight pieces, sesame-tomato achar", "200.00", False, "Chinese & Asian", 40),
        ("Phagshapa", "Pork with radish and dry chilli", "380.00", False, "Main Course", 20),
        ("Gundruk Soup", "Fermented-greens soup", "140.00", True, "Soups & Salads", 25),
        ("Sel Roti", "Ring-shaped rice bread", "90.00", True, "Bakery & Cakes", 30),
        ("Shaphaley", "Fried bread stuffed with spiced meat", "180.00", False, "Street Food & Snacks", 30),
    ],
    "island_seafood": [
        ("Grilled Red Snapper", "Lime, garlic, island greens", "480.00", False, "Main Course", 15),
        ("Crab Masala", "Mud crab in a coconut-chilli masala", "560.00", False, "Main Course", 10),
        ("Prawn Fry", "", "380.00", False, "Starters", 20),
        ("Coconut Rice", "", "160.00", True, "Rice & Biryani", 30),
        ("Veg Coconut Curry", "", "220.00", True, "Main Course", 25),
        ("Tender Coconut Water", "", "70.00", True, "Beverages", 60),
    ],
    "lakshadweep": [
        ("Mas Podi with Rice", "Dried tuna, coconut and spices", "260.00", False, "Thalis & Combos", 20),
        ("Tuna Curry", "Coconut-based island curry", "320.00", False, "Main Course", 20),
        ("Kilanji", "Thin rice crêpes with banana-coconut", "120.00", True, "Breakfast", 25),
        ("Octopus Fry", "", "380.00", False, "Starters", 15),
        ("Tender Coconut Water", "", "60.00", True, "Beverages", 60),
    ],
    "chaat": [
        ("Pani Puri", "Eight, spicy and sweet water", "70.00", True, "Street Food & Snacks", None),
        ("Papdi Chaat", "", "90.00", True, "Street Food & Snacks", 60),
        ("Aloo Tikki Chaat", "", "100.00", True, "Street Food & Snacks", 60),
        ("Dahi Bhalla", "", "110.00", True, "Street Food & Snacks", 50),
        ("Chole Bhature", "Two bhature, Pindi chole", "180.00", True, "Thalis & Combos", 40),
        ("Raj Kachori", "", "130.00", True, "Street Food & Snacks", 40),
        ("Jalebi with Rabri", "", "120.00", True, "Desserts & Sweets", 40),
        ("Masala Chai", "", "40.00", True, "Beverages", None),
    ],
    "indo_chinese": [
        ("Hot and Sour Soup", "", "140.00", True, "Soups & Salads", None),
        ("Veg Spring Rolls", "Four rolls", "180.00", True, "Starters", 40),
        ("Chilli Paneer", "", "260.00", True, "Chinese & Asian", 30),
        ("Chilli Chicken", "", "300.00", False, "Chinese & Asian", 30),
        ("Veg Hakka Noodles", "", "200.00", True, "Chinese & Asian", None),
        ("Schezwan Fried Rice", "", "220.00", True, "Chinese & Asian", None),
        ("Veg Manchurian", "Dry or gravy", "230.00", True, "Chinese & Asian", 30),
        ("Darsaan with Ice Cream", "Honey-fried noodles", "160.00", True, "Desserts & Sweets", 25),
    ],
    "pizza": [
        ("Margherita", "Tomato, mozzarella, basil", "290.00", True, "Pizza & Pasta", None),
        ("Paneer Tikka Pizza", "", "390.00", True, "Pizza & Pasta", None),
        ("Farmhouse Pizza", "Peppers, onion, mushroom, corn", "360.00", True, "Pizza & Pasta", None),
        ("Pepperoni Pizza", "", "450.00", False, "Pizza & Pasta", None),
        ("Penne Arrabbiata", "", "320.00", True, "Pizza & Pasta", None),
        ("Garlic Bread with Cheese", "", "180.00", True, "Starters", 40),
        ("Caesar Salad", "", "260.00", True, "Soups & Salads", 25),
        ("Tiramisu", "", "220.00", True, "Desserts & Sweets", 20),
    ],
    "burgers": [
        ("Aloo Tikki Burger", "", "120.00", True, "Burgers & Sandwiches", 60),
        ("Crispy Chicken Burger", "", "220.00", False, "Burgers & Sandwiches", 50),
        ("Paneer Makhani Burger", "", "200.00", True, "Burgers & Sandwiches", 40),
        (
            "Bombay Masala Toast Sandwich",
            "Grilled, with potato and green chutney",
            "140.00",
            True,
            "Burgers & Sandwiches",
            50,
        ),
        ("Peri Peri Fries", "", "130.00", True, "Street Food & Snacks", None),
        ("Chocolate Thick Shake", "", "180.00", True, "Beverages", None),
        ("Cold Coffee", "", "150.00", True, "Beverages", None),
    ],
    "cafe": [
        ("Cappuccino", "", "160.00", True, "Beverages", None),
        ("Masala Chai", "", "70.00", True, "Beverages", None),
        ("Butter Croissant", "", "140.00", True, "Bakery & Cakes", 30),
        ("Banana Walnut Bread", "", "150.00", True, "Bakery & Cakes", 20),
        ("Chocolate Brownie", "", "140.00", True, "Bakery & Cakes", 30),
        ("Avocado Toast", "Sourdough, chilli flakes, lime", "280.00", True, "Breakfast", 20),
        ("Veg Puff", "", "50.00", True, "Bakery & Cakes", 40),
        ("Blueberry Cheesecake", "", "260.00", True, "Desserts & Sweets", 15),
    ],
    "healthy": [
        ("Millet Khichdi Bowl", "Foxtail millet, moong, vegetables", "240.00", True, "Healthy Bowls", 25),
        ("Grilled Chicken Quinoa Bowl", "", "340.00", False, "Healthy Bowls", 25),
        ("Paneer Power Bowl", "Brown rice, paneer, greens, hummus", "300.00", True, "Healthy Bowls", 25),
        ("Sprouts Chaat Salad", "", "180.00", True, "Soups & Salads", 30),
        ("Tomato Basil Soup", "", "160.00", True, "Soups & Salads", None),
        ("Mango Smoothie", "With yoghurt, no added sugar", "170.00", True, "Beverages", None),
        ("Ragi Cookies", "Four", "120.00", True, "Bakery & Cakes", 40),
    ],
    "desserts": [
        ("Kulfi Falooda", "", "150.00", True, "Desserts & Sweets", 40),
        ("Rabri", "", "120.00", True, "Desserts & Sweets", 30),
        ("Gulab Jamun", "Two, warm", "80.00", True, "Desserts & Sweets", 60),
        ("Gajar ka Halwa", "", "140.00", True, "Desserts & Sweets", 30),
        ("Hot Chocolate Fudge Sundae", "", "220.00", True, "Desserts & Sweets", 30),
        ("Black Forest Pastry", "", "120.00", True, "Bakery & Cakes", 30),
        ("Mango Lassi", "", "110.00", True, "Beverages", None),
    ],
    "juice_bar": [
        ("Fresh Lime Soda", "Sweet, salted or mixed", "70.00", True, "Beverages", None),
        ("Sugarcane Juice", "With ginger and lemon", "60.00", True, "Beverages", None),
        ("Watermelon Juice", "", "90.00", True, "Beverages", None),
        ("ABC Juice", "Apple, beetroot, carrot", "130.00", True, "Beverages", None),
        ("Fruit Bowl", "Seasonal cut fruit", "150.00", True, "Healthy Bowls", 20),
    ],
    "breakfast_north": [
        ("Aloo Paratha", "Two, with curd and white butter", "150.00", True, "Breakfast", None),
        ("Poha Jalebi", "Indori poha with sev and jalebi", "90.00", True, "Breakfast", 60),
        ("Bedmi Puri Aloo", "", "120.00", True, "Breakfast", 40),
        ("Kachori Sabzi", "", "100.00", True, "Breakfast", 50),
        ("Masala Chai", "", "40.00", True, "Beverages", None),
    ],
}

# (key, name). Email: firstname.lastname@partners.quickserve.dev
OWNERS = [
    ("delhi", "Aarav Malhotra"),
    ("mumbai", "Meher Kapoor"),
    ("bengaluru", "Kiran Rao"),
    ("tamil", "Lakshmi Narayanan"),
    ("kerala", "Anil Menon"),
    ("hyderabad", "Farhan Qureshi"),
    ("andhra", "Sravani Reddy"),
    ("kolkata", "Debjani Sen"),
    ("odisha", "Subhashree Mohanty"),
    ("bihar", "Rakesh Sinha"),
    ("assam", "Bhupen Bora"),
    ("hills_ne", "Thoiba Singh"),
    ("sikkim", "Pema Bhutia"),
    ("gujarat", "Hetal Shah"),
    ("rajasthan", "Vikram Rathore"),
    ("up", "Nidhi Tiwari"),
    ("central", "Saurabh Jain"),
    ("hills", "Ritu Negi"),
    ("kashmir", "Irfan Wani"),
    ("ladakh", "Stanzin Dolma"),
    ("punjab", "Gurpreet Sandhu"),
    ("goa", "Joanna Fernandes"),
    ("islands", "Rahul Das"),
    ("chains_food", "Harshita Bansal"),  # runs pizza and burger outlets in several cities
    ("chains_cafe", "Neil D'Souza"),  # cafés and Chinese kitchens in several cities
]

# (store, city, pincode, street/locality for the address, cuisines, prep minutes, menu templates, owner)
STORES = [
    # Delhi NCR
    (
        "Dilli Haveli Kitchen",
        "New Delhi",
        "110001",
        "Connaught Place",
        "North Indian, Punjabi",
        25,
        ["punjabi"],
        "delhi",
    ),
    (
        "Chandni Chowk Chaat House",
        "Delhi",
        "110006",
        "Chandni Chowk",
        "Street Food, North Indian",
        12,
        ["chaat", "breakfast_north"],
        "delhi",
    ),
    (
        "Hauz Khas Green Bowl",
        "New Delhi",
        "110016",
        "Hauz Khas Village",
        "Healthy, Salads",
        15,
        ["healthy", "juice_bar"],
        "delhi",
    ),
    (
        "Crustwala Pizzeria Gurugram",
        "Gurugram",
        "122002",
        "DLF Phase 2",
        "Pizza, Italian",
        20,
        ["pizza"],
        "chains_food",
    ),
    ("Bunfire Burgers Noida", "Noida", "201301", "Sector 18", "Burgers, Fast Food", 15, ["burgers"], "chains_food"),
    ("Jade Lantern Noida", "Noida", "201301", "Sector 18", "Chinese, Asian", 18, ["indo_chinese"], "chains_cafe"),
    # Punjab, Haryana-adjacent, Himachal, Uttarakhand, J&K, Ladakh
    (
        "Amritsari Tandoor",
        "Amritsar",
        "143001",
        "Near Golden Temple",
        "North Indian, Punjabi",
        20,
        ["punjabi"],
        "punjab",
    ),
    ("Kulcha Junction", "Amritsar", "143001", "Hall Bazaar", "Street Food, Punjabi", 12, ["chaat"], "punjab"),
    (
        "Ludhiana Dhaba Express",
        "Ludhiana",
        "141001",
        "Clock Tower",
        "North Indian, Punjabi",
        22,
        ["punjabi", "breakfast_north"],
        "punjab",
    ),
    ("Pahadi Rasoi Shimla", "Shimla", "171001", "The Mall", "Himachali, Pahadi", 25, ["pahadi"], "hills"),
    ("Mall Road Bakehouse", "Shimla", "171001", "The Mall", "Cafe, Bakery", 10, ["cafe"], "hills"),
    (
        "Doon Valley Kitchen",
        "Dehradun",
        "248001",
        "Rajpur Road",
        "Pahadi, Uttarakhandi, North Indian",
        25,
        ["pahadi", "punjabi"],
        "hills",
    ),
    ("Wazwan House Srinagar", "Srinagar", "190001", "Lal Chowk", "Kashmiri", 30, ["kashmiri"], "kashmir"),
    (
        "Jammu Kalari Corner",
        "Jammu",
        "180001",
        "Raghunath Bazaar",
        "Kashmiri, North Indian, Street Food",
        15,
        ["kashmiri", "chaat"],
        "kashmir",
    ),
    ("Leh Yak Café", "Leh", "194101", "Main Bazaar", "Ladakhi, Tibetan", 20, ["ladakhi"], "ladakh"),
    # Rajasthan and Gujarat, Daman and Diu, Dadra and Nagar Haveli
    ("Pink City Thali House", "Jaipur", "302001", "M.I. Road", "Rajasthani", 25, ["rajasthani"], "rajasthan"),
    ("Jaipur Kachori Kona", "Jaipur", "302001", "M.I. Road", "Street Food, Rajasthani", 10, ["chaat"], "rajasthan"),
    ("Blue City Rasoi", "Jodhpur", "342001", "Sardar Market", "Rajasthani, Marwari", 25, ["rajasthani"], "rajasthan"),
    (
        "Lake Palace Kitchen",
        "Udaipur",
        "313001",
        "Lal Ghat",
        "Rajasthani, North Indian",
        25,
        ["rajasthani", "punjabi"],
        "rajasthan",
    ),
    ("Navrangpura Thali Ghar", "Ahmedabad", "380009", "Navrangpura", "Gujarati", 20, ["gujarati"], "gujarat"),
    (
        "Manek Chowk Midnight Bites",
        "Ahmedabad",
        "380009",
        "Navrangpura",
        "Street Food, Gujarati, Sandwiches",
        12,
        ["chaat", "burgers"],
        "gujarat",
    ),
    ("Surti Swaad", "Surat", "395007", "Ghod Dod Road", "Gujarati, Street Food", 15, ["gujarati"], "gujarat"),
    (
        "Daman Seaside Kitchen",
        "Daman",
        "396210",
        "Devka Beach Road",
        "Seafood, Gujarati",
        25,
        ["goan", "gujarati"],
        "gujarat",
    ),
    (
        "Silvassa Tribal Treats",
        "Silvassa",
        "396230",
        "Silvassa",
        "Gujarati, Street Food",
        20,
        ["gujarati", "chaat"],
        "gujarat",
    ),
    # Maharashtra and Goa
    (
        "Andheri Vada Pav Co.",
        "Mumbai",
        "400058",
        "Andheri West",
        "Maharashtrian, Street Food",
        10,
        ["maharashtrian"],
        "mumbai",
    ),
    ("Bandra Irani Café", "Mumbai", "400050", "Bandra West", "Parsi, Cafe", 18, ["parsi", "cafe"], "mumbai"),
    ("Fort Coastal Curry House", "Mumbai", "400001", "Fort", "Malvani, Seafood, Goan", 25, ["goan"], "mumbai"),
    ("Crustwala Pizzeria Bandra", "Mumbai", "400050", "Bandra West", "Pizza, Italian", 20, ["pizza"], "chains_food"),
    (
        "Koregaon Park Brew Lab",
        "Pune",
        "411001",
        "Koregaon Park",
        "Cafe, Bakery",
        12,
        ["cafe", "desserts"],
        "chains_cafe",
    ),
    ("Puneri Misal Adda", "Pune", "411001", "Koregaon Park", "Maharashtrian", 15, ["maharashtrian"], "mumbai"),
    (
        "Sitabuldi Saoji Kitchen",
        "Nagpur",
        "440001",
        "Sitabuldi",
        "Maharashtrian, Saoji",
        20,
        ["maharashtrian"],
        "central",
    ),
    ("Panjim Taverna", "Panaji", "403001", "Fontainhas", "Goan, Seafood", 25, ["goan"], "goa"),
    ("Mandovi Bakery & Café", "Panaji", "403001", "18th June Road", "Cafe, Bakery, Goan", 12, ["cafe"], "goa"),
    # Karnataka
    (
        "Koramangala Tiffin Room",
        "Bengaluru",
        "560034",
        "Koramangala 5th Block",
        "South Indian, Udupi",
        12,
        ["udupi"],
        "bengaluru",
    ),
    (
        "Indiranagar Brew Lab",
        "Bengaluru",
        "560038",
        "100 Feet Road, Indiranagar",
        "Cafe, Bakery, Healthy",
        12,
        ["cafe", "healthy"],
        "chains_cafe",
    ),
    (
        "Jayanagar Darshini",
        "Bengaluru",
        "560011",
        "4th Block, Jayanagar",
        "South Indian, Udupi",
        10,
        ["udupi"],
        "bengaluru",
    ),
    (
        "Crustwala Pizzeria Koramangala",
        "Bengaluru",
        "560034",
        "Koramangala 7th Block",
        "Pizza, Italian",
        20,
        ["pizza"],
        "chains_food",
    ),
    (
        "Jade Lantern Indiranagar",
        "Bengaluru",
        "560038",
        "Indiranagar",
        "Chinese, Asian",
        18,
        ["indo_chinese"],
        "chains_cafe",
    ),
    (
        "Mysuru Palace Meals",
        "Mysuru",
        "570001",
        "Sayyaji Rao Road",
        "South Indian, Karnataka",
        15,
        ["udupi"],
        "bengaluru",
    ),
    # Tamil Nadu and Puducherry
    (
        "T. Nagar Mess",
        "Chennai",
        "600017",
        "Ranganathan Street, T. Nagar",
        "South Indian, Chettinad, Tamil",
        15,
        ["chettinad", "udupi"],
        "tamil",
    ),
    ("Adyar Filter Kaapi House", "Chennai", "600020", "Adyar", "South Indian, Tamil", 10, ["udupi"], "tamil"),
    ("Bunfire Burgers Adyar", "Chennai", "600020", "Adyar", "Burgers, Fast Food", 15, ["burgers"], "chains_food"),
    ("Madurai Kari Virundhu", "Madurai", "625001", "West Masi Street", "Chettinad, Tamil", 20, ["chettinad"], "tamil"),
    (
        "Kovai Annapoorani Mess",
        "Coimbatore",
        "641002",
        "R.S. Puram",
        "South Indian, Tamil",
        15,
        ["udupi", "chettinad"],
        "tamil",
    ),
    (
        "White Town Bistro",
        "Puducherry",
        "605001",
        "White Town",
        "Cafe, French-Tamil, Seafood",
        20,
        ["cafe", "island_seafood"],
        "tamil",
    ),
    # Kerala and Lakshadweep
    (
        "Ernakulam Sadya Hall",
        "Kochi",
        "682016",
        "M.G. Road, Ernakulam",
        "Kerala, South Indian",
        20,
        ["kerala"],
        "kerala",
    ),
    (
        "Thiruvananthapuram Thattukada",
        "Thiruvananthapuram",
        "695001",
        "Statue Junction",
        "Kerala, Street Food",
        15,
        ["kerala"],
        "kerala",
    ),
    (
        "Kavaratti Lagoon Kitchen",
        "Kavaratti",
        "682555",
        "Kavaratti",
        "Lakshadweep, Seafood",
        25,
        ["lakshadweep"],
        "kerala",
    ),
    # Telangana and Andhra Pradesh
    (
        "Charminar Biryani Ghar",
        "Hyderabad",
        "500002",
        "Near Charminar",
        "Hyderabadi, Biryani, Mughlai",
        25,
        ["hyderabadi"],
        "hyderabad",
    ),
    (
        "Banjara Hills Irani Café",
        "Hyderabad",
        "500034",
        "Road No. 12, Banjara Hills",
        "Hyderabadi, Cafe",
        12,
        ["hyderabadi", "cafe"],
        "hyderabad",
    ),
    (
        "Gachibowli Andhra Bhojanam",
        "Hyderabad",
        "500032",
        "Gachibowli",
        "Andhra, South Indian",
        20,
        ["andhra"],
        "andhra",
    ),
    (
        "Crustwala Pizzeria Gachibowli",
        "Hyderabad",
        "500032",
        "Gachibowli",
        "Pizza, Italian",
        20,
        ["pizza"],
        "chains_food",
    ),
    ("Vizag Coastal Ruchulu", "Visakhapatnam", "530016", "Dwaraka Nagar", "Andhra, Seafood", 20, ["andhra"], "andhra"),
    (
        "Benz Circle Tiffins",
        "Vijayawada",
        "520010",
        "Benz Circle",
        "Andhra, South Indian",
        12,
        ["andhra", "udupi"],
        "andhra",
    ),
    # East
    (
        "Park Street Bawarchi",
        "Kolkata",
        "700016",
        "Park Street",
        "Bengali, Mughlai, Biryani",
        25,
        ["bengali"],
        "kolkata",
    ),
    (
        "Gariahat Mishti Mahal",
        "Kolkata",
        "700019",
        "Gariahat",
        "Bengali, Sweets",
        10,
        ["bengali", "desserts"],
        "kolkata",
    ),
    (
        "Jade Lantern Salt Lake",
        "Kolkata",
        "700091",
        "Sector V, Salt Lake",
        "Chinese, Asian",
        18,
        ["indo_chinese"],
        "chains_cafe",
    ),
    (
        "Salt Lake Kathi Roll Co.",
        "Kolkata",
        "700091",
        "Sector V, Salt Lake",
        "Bengali, Street Food",
        12,
        ["bengali"],
        "kolkata",
    ),
    ("Ekamra Odia Kitchen", "Bhubaneswar", "751007", "Saheed Nagar", "Odia", 20, ["odia"], "odisha"),
    ("Patna Litti Ghar", "Patna", "800001", "Gandhi Maidan", "Bihari, Street Food", 15, ["bihari"], "bihar"),
    (
        "Ranchi Jharkhandi Rasoi",
        "Ranchi",
        "834001",
        "Main Road",
        "Jharkhandi, Bihari, North Indian",
        20,
        ["bihari", "punjabi"],
        "bihar",
    ),
    (
        "Raipur Chhattisgarhi Angan",
        "Raipur",
        "492001",
        "Pandri",
        "Chhattisgarhi, North Indian",
        20,
        ["breakfast_north", "punjabi"],
        "central",
    ),
    # Northeast
    ("Guwahati Pitha House", "Guwahati", "781005", "G.S. Road", "Assamese, Northeast", 25, ["assamese"], "assam"),
    (
        "Brahmaputra Momo Bar",
        "Guwahati",
        "781005",
        "G.S. Road",
        "Tibetan, Chinese, Northeast",
        15,
        ["indo_chinese", "naga"],
        "assam",
    ),
    ("Police Bazar Jadoh Stall", "Shillong", "793001", "Police Bazar", "Khasi, Northeast", 20, ["khasi"], "assam"),
    (
        "Agartala Mui Borok Kitchen",
        "Agartala",
        "799001",
        "Agartala",
        "Tripuri, Northeast",
        20,
        ["tripuri", "assamese"],
        "assam",
    ),
    (
        "Imphal Ima Keithel Kitchen",
        "Imphal",
        "795001",
        "Khwairamband",
        "Manipuri, Northeast",
        20,
        ["manipuri"],
        "hills_ne",
    ),
    ("Aizawl Hills Kitchen", "Aizawl", "796001", "Zarkawt", "Mizo, Northeast", 20, ["mizo"], "hills_ne"),
    ("Kohima Hornbill Kitchen", "Kohima", "797001", "Kohima", "Naga, Northeast", 25, ["naga"], "hills_ne"),
    (
        "Itanagar Hill Kitchen",
        "Itanagar",
        "791111",
        "Ganga Market",
        "Arunachali, Northeast",
        20,
        ["arunachali"],
        "hills_ne",
    ),
    (
        "M.G. Marg Momo House",
        "Gangtok",
        "737101",
        "M.G. Marg",
        "Sikkimese, Tibetan, Northeast",
        15,
        ["sikkimese"],
        "sikkim",
    ),
    # Central and North
    ("Bhopal Bazaar Kitchen", "Bhopal", "462011", "M.P. Nagar", "Mughlai, North Indian", 22, ["awadhi"], "central"),
    (
        "Indori Poha Point",
        "Indore",
        "452010",
        "Vijay Nagar",
        "Street Food, Breakfast",
        10,
        ["breakfast_north", "chaat"],
        "central",
    ),
    ("Hazratganj Awadh Kitchen", "Lucknow", "226001", "Hazratganj", "Awadhi, Lucknowi, Mughlai", 25, ["awadhi"], "up"),
    (
        "Kashi Chaat Bhandar",
        "Varanasi",
        "221001",
        "Godowlia",
        "Street Food, North Indian",
        12,
        ["chaat", "breakfast_north"],
        "up",
    ),
    (
        "Agra Petha & Paratha",
        "Agra",
        "282001",
        "Sadar Bazaar",
        "North Indian, Sweets",
        18,
        ["breakfast_north", "desserts"],
        "up",
    ),
    (
        "Bunfire Burgers Lucknow",
        "Lucknow",
        "226001",
        "Hazratganj",
        "Burgers, Fast Food",
        15,
        ["burgers"],
        "chains_food",
    ),
    # Andaman and Nicobar
    (
        "Port Blair Catch of the Day",
        "Port Blair",
        "744101",
        "Aberdeen Bazaar",
        "Seafood, Andaman",
        25,
        ["island_seafood"],
        "islands",
    ),
]

# The original seven, placed in the pincodes table (Pal Dhaba's Sector 28 isn't
# listed against a pincode in the directory, so it keeps only its city).
ORIGINAL_PLACES = {
    "Pal Dhaba": ("Chandigarh", None),
    "Sindhi Sweets": ("Chandigarh", "160017"),
    "Dosa Junction": ("Chandigarh", "160022"),
    "Marwar Rasoi": ("Chandigarh", "160022"),
    "Kathiyawadi Thaal": ("Chandigarh", "160009"),
    "Seven Sisters Kitchen": ("Chandigarh", "160022"),
    "Momo Point": ("Mohali", "160062"),
}
ORIGINAL_CATEGORIES = {
    "Dal Makhani": "Main Course", "Butter Chicken": "Main Course", "Butter Naan": "Breads",
    "Kadhai Paneer": "Main Course", "Chole Bhature": "Thalis & Combos", "Samosa": "Street Food & Snacks",
    "Rasmalai": "Desserts & Sweets", "Masala Chai": "Beverages", "Masala Dosa": "Breakfast",
    "Idli Sambar": "Breakfast", "Filter Coffee": "Beverages", "Veg Steamed Momos": "Chinese & Asian",
    "Chicken Momos": "Chinese & Asian", "Thukpa": "Soups & Salads", "Dal Baati Churma": "Thalis & Combos",
    "Gatte ki Sabzi": "Main Course", "Laal Maas": "Main Course", "Ker Sangri": "Main Course",
    "Gujarati Thali": "Thalis & Combos", "Khaman Dhokla": "Street Food & Snacks", "Methi Thepla": "Breads",
    "Undhiyu": "Main Course", "Assamese Thali": "Thalis & Combos", "Masor Tenga": "Main Course",
    "Smoked Pork with Bamboo Shoot": "Main Course", "Veg Momos": "Chinese & Asian",
}  # fmt: skip


def partner_password(i: int) -> str:
    """Public on local/CI (handy for trying each owner); unguessable on a live server."""
    if get_settings().environment in PUBLIC_PASSWORD_ENVIRONMENTS:
        return f"partner-pass-{i}"
    return secrets.token_urlsafe(24)


def owner_email(name: str) -> str:
    local = ".".join(part.lower().replace("'", "") for part in name.split())
    return f"{local}@{PARTNER_DOMAIN}"


def _owners(db) -> dict[str, User]:
    found: dict[str, User] = {}
    for i, (key, name) in enumerate(OWNERS, start=1):
        email = owner_email(name)
        user = db.execute(select(User).where(User.email == email)).scalar_one_or_none()
        if user is None:
            user = User(name=name, email=email, role=Role.STORE_OWNER, password_hash=hash_password(partner_password(i)))
            db.add(user)
            db.flush()
        found[key] = user
    db.commit()
    return found


def _price(base: str, city_factor: float) -> Decimal:
    """Round to the nearest 10 rupees, like a printed menu."""
    return Decimal(max(10, round(float(base) * city_factor / 10) * 10)).quantize(Decimal("0.01"))


METROS = {"Mumbai", "New Delhi", "Delhi", "Bengaluru", "Gurugram", "Hyderabad", "Chennai", "Kolkata", "Pune", "Noida"}


def add_catalog(db, demo_owner: User) -> int:
    """Owners, stores and menus across India. Safe to run again: existing stores
    (by name) are left alone. Returns how many stores were added."""
    owners = _owners(db)
    existing = set(db.execute(select(Restaurant.name)).scalars())
    added = 0
    for name, city, pin, street, cuisines, prep, menus, owner_key in STORES:
        if name in existing:
            continue
        place = db.get(Pincode, pin)
        if place is None:
            raise SystemExit(f"Seed store {name}: pincode {pin} isn't in the pincodes table")
        rng = random.Random(name)  # same store, same jitter, on every machine
        store = Restaurant(
            name=name,
            address=f"{street}, {city} {pin}",
            city=city,
            pincode=pin,
            packaging_charge=Decimal(rng.choice(["10.00", "15.00", "20.00"])),
            latitude=Decimal(str(round(float(place.latitude) + rng.uniform(-0.004, 0.004), 6))),
            longitude=Decimal(str(round(float(place.longitude) + rng.uniform(-0.004, 0.004), 6))),
            cuisines=cuisines,
            avg_prep_minutes=prep,
        )
        db.add(store)
        db.commit()
        with transaction(db):
            give_store(db, owners[owner_key], store, primary=True)
            give_store(db, demo_owner, store, primary=False)
        factor = 1.1 if city in METROS else 1.0
        seen: set[str] = set()
        for template in menus:
            for dish, description, price, veg, category, stock in MENUS[template]:
                if dish in seen:
                    continue
                seen.add(dish)
                data = MenuItemCreate(
                    name=dish,
                    description=description,
                    price=_price(price, factor),
                    is_veg=veg,
                    category=category,
                    track_stock=stock is not None,
                    stock=stock,
                )
                create_menu_item(db, store.id, data, demo_owner)
        added += 1
    if added:
        print(f"Added {added} stores across India ({len(OWNERS)} store owners, @{PARTNER_DOMAIN})")
    return added


def place_originals(db) -> None:
    """City and pincode for the first seven, and categories for their dishes. Only
    fills blanks, so an owner's later changes are kept."""
    for name, (city, pin) in ORIGINAL_PLACES.items():
        r = db.execute(select(Restaurant).where(Restaurant.name == name)).scalar_one_or_none()
        if r is not None and r.city is None:
            r.city, r.pincode = city, pin
    changed = set()
    for item in db.execute(
        select(MenuItem).join(Restaurant).where(Restaurant.name.in_(list(ORIGINAL_PLACES)))
    ).scalars():
        wanted = ORIGINAL_CATEGORIES.get(item.name)
        if wanted and item.category == "Main Course" and wanted != "Main Course":
            item.category = wanted
            changed.add(item.restaurant_id)
    db.commit()
    for restaurant_id in changed:  # the cached customer menu still has the old categories
        menu_cache.invalidate(restaurant_id)
