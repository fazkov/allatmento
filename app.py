import streamlit as st
import psycopg2
import base64
import binascii
import hmac
import hashlib
import os
import re
import stripe
import smtplib
import ssl
from email.message import EmailMessage
from contextlib import contextmanager
import secrets
from datetime import datetime, timezone
import math
import json
import urllib.request
import urllib.parse

# =====================================================
# 1. OLDALBEÁLLÍTÁSOK
# =====================================================

st.set_page_config(
    page_title="Gazdikereső",
    page_icon="🐶",
    layout="wide"
)


# FÖLDRAJZI TÁVOLSÁG SZÁMÍTÁSA

def calculate_distance(lat1, lon1, lat2, lon2):
    if any(v is None for v in (lat1, lon1, lat2, lon2)):
        return None

    radius = 6371.0

    lat1, lon1, lat2, lon2 = map(
        math.radians,
        map(float, (lat1, lon1, lat2, lon2))
    )

    dlat = lat2 - lat1
    dlon = lon2 - lon1

    a = (
        math.sin(dlat / 2) ** 2
        + math.cos(lat1) * math.cos(lat2)
        * math.sin(dlon / 2) ** 2
    )

    return 2 * radius * math.asin(
        math.sqrt(min(1.0, max(0.0, a)))
    )


MAX_IMAGE_SIZE = 5 * 1024 * 1024

# STRIPE FIZETÉSI BEÁLLÍTÁSOK
stripe.api_key = os.getenv("STRIPE_SECRET_KEY")
STRIPE_PRICE_ID = os.getenv("STRIPE_PRICE_ID")
# # =====================================================
# AUTOMATIKUS E-MAIL-KÜLDÉS
# =====================================================

def send_email(recipient, subject, body):
    import json
    import urllib.request

    try:
        api_key = os.getenv("BREVO_API_KEY")
        sender = os.getenv("BREVO_SENDER_EMAIL")

        if not api_key or not sender or not recipient:
            print("Brevo: hiányzó beállítás.")
            return False

        payload = {
            "sender": {
                "name": "Mancspárosító",
                "email": sender
            },
            "to": [{"email": recipient}],
            "subject": subject,
            "textContent": body
        }

        request = urllib.request.Request(
            "https://api.brevo.com/v3/smtp/email",
            data=json.dumps(payload).encode("utf-8"),
            headers={
                "api-key": api_key,
                "Content-Type": "application/json",
                "Accept": "application/json"
            },
            method="POST"
        )

        with urllib.request.urlopen(request, timeout=15) as response:
            return response.status == 201

    except Exception as exc:
        print(f"Brevo hiba: {type(exc).__name__}")
        return False        
# =====================================================

def get_connection():

    db_url = os.getenv("DB_URL")

    if not db_url:
        raise RuntimeError("Nincs beállítva a DB_URL!")

    return psycopg2.connect(
        db_url,
        connect_timeout=10,
        sslmode="require"
    )


@contextmanager
def database_connection():

    conn = get_connection()

    try:
        yield conn
        conn.commit()

    except Exception:
        conn.rollback()
        raise

    finally:
        conn.close()


# =====================================================
# 3. ADATBÁZIS LÉTREHOZÁSA ÉS FRISSÍTÉSE
# =====================================================

def init_database():

    with database_connection() as conn:

        with conn.cursor() as cursor:

            cursor.execute("""
                CREATE TABLE IF NOT EXISTS dogs (
                    id SERIAL PRIMARY KEY,
                    name TEXT NOT NULL,
                    size TEXT,
                    energy_level INTEGER,
                    needs_garden BOOLEAN DEFAULT FALSE,
                    kid_friendly BOOLEAN DEFAULT FALSE,
                    experience_required BOOLEAN DEFAULT FALSE,
                    shelter_name TEXT,
                    shelter_contact TEXT,
                    image_data TEXT
                )
            """)

            columns = {
                "size": "TEXT",
                "energy_level": "INTEGER",
                "needs_garden": "BOOLEAN DEFAULT FALSE",
                "kid_friendly": "BOOLEAN DEFAULT FALSE",
                "experience_required": "BOOLEAN DEFAULT FALSE",
                "shelter_name": "TEXT",
                "shelter_contact": "TEXT",
                "image_data": "TEXT"
            }

            for column, definition in columns.items():

                cursor.execute(
                    f"""
                    ALTER TABLE dogs
                    ADD COLUMN IF NOT EXISTS {column} {definition}
                    """
                )# =====================================================
# 4. KÉPEK KEZELÉSE
# =====================================================

def process_image(image_file):

    if image_file is None:
        return None

    image_data = image_file.getvalue()

    if len(image_data) > MAX_IMAGE_SIZE:
        raise ValueError("A kép maximum 5 MB lehet!")

    if image_file.type not in (
        "image/jpeg",
        "image/png"
    ):
        raise ValueError("Csak JPG és PNG képek tölthetők fel!")

    if not (
        image_data.startswith(b"\xff\xd8\xff")
        or image_data.startswith(b"\x89PNG\r\n\x1a\n")
    ):
        raise ValueError("Érvénytelen képfájl!")

    return base64.b64encode(
        image_data
    ).decode("utf-8")


def decode_image(image_data):

    if not image_data:
        return None

    try:

        decoded = base64.b64decode(
            image_data,
            validate=True
        )

        if (
            decoded.startswith(b"\xff\xd8\xff")
            or decoded.startswith(b"\x89PNG\r\n\x1a\n")
        ):
            return decoded

        return None

    except (ValueError, binascii.Error):
        return None


# =====================================================
# 5. KUTYA MENTÉSE
# =====================================================

def save_dog(
    name,
    size,
    energy,
    garden,
    kids,
    exp,
    shelter_name,
    shelter_contact,
    image_base64
):

    with database_connection() as conn:

        with conn.cursor() as cursor:

            cursor.execute("""
                INSERT INTO dogs (
                    name,
                    size,
                    energy_level,
                    needs_garden,
                    kid_friendly,
                    experience_required,
                    shelter_name,
                    shelter_contact,
                    image_data
                )
                VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)
            """, (
                name,
                size,
                energy,
                garden,
                kids,
                exp,
                shelter_name,
                shelter_contact,
                image_base64
            ))


# =====================================================
# 6. KUTYA TÖRLÉSE
# =====================================================

def delete_dog(dog_id):

    with database_connection() as conn:

        with conn.cursor() as cursor:

            cursor.execute(
                "DELETE FROM dogs WHERE id = %s",
                (dog_id,)
            )

            return cursor.rowcount > 0


# =====================================================
# 7. KUTYÁK LEKÉRDEZÉSE
# =====================================================

def get_all_dogs(approved_only=False):

    with database_connection() as conn:

        with conn.cursor() as cursor:

            cursor.execute("""
               SELECT
    d.id,
    d.name,
    d.size,
    d.energy_level,
    d.needs_garden,
    d.kid_friendly,
    d.experience_required,
    d.shelter_name,
    d.shelter_contact,
    d.image_data,
    CASE
        WHEN s.status = 'approved'
         AND s.plan = 'plus'
         AND s.plus_expires_at > NOW()
        THEN TRUE
        ELSE FALSE
    END AS is_plus,
d.is_featured,
d.age_months,
d.city,
d.county,
d.latitude,
d.longitude
FROM dogs AS d
LEFT JOIN shelter_accounts AS s
    ON d.shelter_account_id = s.id
WHERE (NOT %s OR s.status = 'approved')
ORDER BY d.id DESC
           """, (approved_only,))

            rows = cursor.fetchall()

        dogs = []

        for d in rows:

            dogs.append({
                "id": d[0],
                "name": d[1],
                "size": d[2] or "Nincs megadva",
                "energy_level": d[3] if d[3] is not None else 3,
                "needs_garden": bool(d[4]),
                "kid_friendly": bool(d[5]),
                "experience_required": bool(d[6]),
                "shelter_name": d[7] or "Nincs megadva",
                
                "shelter_contact": d[8] or "Nincs megadva",
                "image_data": d[9],
                "is_plus": bool(d[10]),
                "is_featured": bool(d[11]) and bool(d[10]),
                "age_months": d[12],
                "city": d[13],
                "county": d[14],
                "latitude": d[15],
                "longitude": d[16]
            })
        return dogs

# ================================================
# 8. PÁROSÍTÁSI RENDSZER
# ================================================

def calculate_match_score(
    dog,
    app_housing,
    app_work,
    app_garden,
    app_kids,
    app_exp
):

    if dog["needs_garden"] and not app_garden:
        return 0

    if dog["experience_required"] and not app_exp:
        return 0

    if app_kids and not dog["kid_friendly"]:
        return 0

    score = 0

    # Kertigény
    score += 20

    # Gyerekbarát tulajdonság
    if app_kids and dog["kid_friendly"]:
        score += 20
    elif not app_kids:
        score += 20

    # Tapasztalat
    if dog["experience_required"] and app_exp:
        score += 20
    elif not dog["experience_required"]:
        score += 20

    # Lakhatás és méret
    if dog["size"] == "Nagy (L)":

        if app_housing == "Kertes ház":
            score += 20
        elif app_garden:
            score += 15
        else:
            score += 5

    else:
        score += 20

    # Energiaszint és egyedüllét
    energy = dog["energy_level"]

    if app_work <= 4:
        score += 20

    elif app_work <= 6:
        score += 15 if energy <= 3 else 10

    elif app_work <= 8:
        score += 15 if energy <= 2 else 5

    else:
        score += 10 if energy <= 2 else 0

    return min(100, max(0, int(score)))


# =====================================================
# 9. KUTYÁK PÁROSÍTÁSA
# =====================================================

def find_matches(
    dogs,
    housing,
    work,
    garden,
    kids,
    exp
):

    matches = []

    for dog in dogs:

        score = calculate_match_score(
            dog,
            housing,
            work,
            garden,
            kids,
            exp
        )

        if score >= 60:
            matches.append((score, dog))

    matches.sort(
        key=lambda item: (
            item[0],
            item[1].get("is_featured", False),
            item[1].get("is_plus", False)
        ),
        reverse=True
    )
 

    return matches


# =====================================================
# 10. KUTYA ADATLAP
# =====================================================

def render_dog_card(dog, score):

    with st.container(border=True):
        if dog.get("is_featured", False):
            st.warning("⭐ KIEMELT GAZDIKERESŐ")
        elif dog.get("is_plus", False):
            st.caption("⭐ Menhely Plusz")
        col1, col2 = st.columns((1, 2))

        with col1:

            image = decode_image(
                dog.get("image_data")
            )

            if image:

                st.image(
                    image,
                    use_container_width=True
                )

            else:

                st.markdown("## 🐕")
                st.caption("Nincs feltöltött fotó")

        with col2:

            st.subheader(
                f"{dog['name']} – {score}%"
            )

            if score >= 90:
                st.success("🥇 Kiváló párosítás!")

            elif score >= 75:
                st.info("👍 Nagyon jó választás lehet!")

            else:
                st.warning("🐾 Érdemes megismerni!")

            st.write(f"**Méret:** {dog['size']}")
            age = dog.get("age_months")
            if age is not None:
                years, months = divmod(int(age), 12)
                st.write(f"**Életkor:** {years} év {months} hónap")
            else:
                st.write("**Életkor:** Nem ismert")

            location = ", ".join(
                part for part in [dog.get("city"), dog.get("county")]
                if part
            )
            st.write(f"**Tartózkodási hely:** {location or 'Nincs megadva'}")
            st.write(
                f"**Energiaszint:** "
                f"{dog['energy_level']}/5"
            )

            st.write(
                f"**Kertigény:** "
                f"{'Igen' if dog['needs_garden'] else 'Nem'}"
            )

            st.write(
                f"**Gyerekbarát:** "
                f"{'Igen' if dog['kid_friendly'] else 'Nem'}"
            )

            st.write(
                f"**Tapasztalt gazdi szükséges:** "
                f"{'Igen' if dog['experience_required'] else 'Nem'}"
            )

            st.write(
                f"🏠 **Menhely:** {dog['shelter_name']}"
            )

            st.write(
                f"📞 **Elérhetőség:** "
                f"{dog['shelter_contact']}"
            )


# =====================================================
# 11. TALÁLATOK MEGJELENÍTÉSE
# =====================================================

def display_matches(matches):

    if not matches:

        st.warning(
            "Sajnos nincs megfelelő kutyatalálat."
        )

        return

    st.success(
        f"🎉 {len(matches)} kutyát találtunk!"
    )

    for score, dog in matches:

        render_dog_card(dog, score)


# =====================================================
# 12. ÉLES KUTYAKERESŐ
# =====================================================

def render_live_search():

    st.header(
        "🔍 Találd meg a tökéletes társat!"
    )

    col1, col2 = st.columns(2)

    with col1:

        app_name = st.text_input(
            "Jelentkező neve",
            key="live_name"
        )

        app_housing = st.selectbox(
            "Lakóhely típusa",
            ("Lakás", "Kertes ház"),
            key="live_housing"
        )

        app_work = st.slider(
            "Napi távol töltött órák",
            0, 12, 4,
            key="live_work"
        )

    with col2:

        app_garden = st.checkbox(
            "Van saját, biztonságos kertem",
            key="live_garden"
        )

        app_kids = st.checkbox(
            "Van kisgyermek a családban",
            key="live_kids"
        )

        app_exp = st.checkbox(
            "Tapasztalt kutyatartó vagyok",
            key="live_exp"
        )
    st.markdown("### További keresési feltételek (opcionális)")

    age_filter = st.selectbox(
        "Kutya életkora",
        [
            "Bármilyen életkor",
            "Kölyök (1 év alatt)",
            "Fiatal (1–3 év)",
            "Felnőtt (3–8 év)",
            "Idős (8 éves kortól)",
            "Nem ismert"
        ],
        key="search_age_filter"
    )

    county_filter = st.selectbox(
        "Vármegye",
        [
            "Összes vármegye",
            "Budapest",
            "Baranya",
            "Bács-Kiskun",
            "Békés",
            "Borsod-Abaúj-Zemplén",
            "Csongrád-Csanád",
            "Fejér",
            "Győr-Moson-Sopron",
            "Hajdú-Bihar",
            "Heves",
            "Jász-Nagykun-Szolnok",
            "Komárom-Esztergom",
            "Nógrád",
            "Pest",
            "Somogy",
            "Szabolcs-Szatmár-Bereg",
            "Tolna",
            "Vas",
            "Veszprém",
            "Zala"
        ],
        key="search_county_filter"
    )

    city_filter = st.text_input(
        "Település",
        placeholder="Pl. Székesfehérvár",
        max_chars=100,
        key="search_city_filter"
    )
    if st.button(
        "🔍 Hozzám illő kutyák keresése",
        type="primary",
        use_container_width=True
    ):

        try:

            dogs = get_all_dogs(approved_only=True)

            if not dogs:

                st.info(
                    "Jelenleg nincs feltöltött kutya."
                )

                return
            filtered_dogs = []

            for dog in dogs:
                age = dog.get("age_months")

                if age_filter == "Nem ismert":
                    if age is not None:
                        continue

                elif age_filter != "Bármilyen életkor":
                    if age is None:
                        continue

                    if age_filter.startswith("Kölyök") and not (0 <= age < 12):
                        continue

                    if age_filter.startswith("Fiatal") and not (12 <= age < 36):
                        continue

                    if age_filter.startswith("Felnőtt") and not (36 <= age < 96):
                        continue

                    if age_filter.startswith("Idős") and age < 96:
                        continue

                if county_filter != "Összes vármegye":
                    if dog.get("county") != county_filter:
                        continue

                if city_filter.strip():
                    if city_filter.strip().casefold() not in (dog.get("city") or "").casefold():
                        continue

                filtered_dogs.append(dog)

            dogs = filtered_dogs

            if not dogs:
                st.info("A megadott szűrési feltételeknek nincs megfelelő kutya.")
                return
            matches = find_matches(
                dogs,
                app_housing,
                app_work,
                app_garden,
                app_kids,
                app_exp
            )

            st.subheader(
                f"✨ Riport: "
                f"{app_name.strip() or 'Jelentkező'} részére"
            )

            display_matches(matches)

        except Exception as e:

            st.error(
                f"Keresési hiba: {e}"
            )


# =====================================================
# 13. DEMÓ MÓD
# =====================================================

def render_demo_tab():

    st.header(
        "🧪 Interaktív Demó Mód"
    )

    st.info(
        "A demó kutyák csak az aktuális munkamenetben jelennek meg."
    )

    with st.expander(
        "➕ Próbakutya feltöltése",
        expanded=True
    ):

        with st.form(
            "demo_form",
            clear_on_submit=True
        ):

            name = st.text_input(
                "Tesztkutya neve"
            )

            shelter = st.text_input(
                "Szervezet neve",
                "Teszt Menhely"
            )

            contact = st.text_input(
                "Elérhetőség",
                "+36 20 111 2222"
            )

            size = st.selectbox(
                "Kutya mérete",
                (
                    "Kicsi (S)",
                    "Közepes (M)",
                    "Nagy (L)"
                )
            )

            energy = st.slider(
                "Energiaszint",
                1, 5, 3
            )

            image_file = st.file_uploader(
                "Kutya fotója",
                type=["jpg", "jpeg", "png"],
                key="demo_image"
            )

            garden = st.checkbox(
                "Kizárólag kertes házba költözhet"
            )

            kids = st.checkbox(
                "Gyerekbarát"
            )

            exp = st.checkbox(
                "Tapasztalt gazdit igényel"
            )

            submitted = st.form_submit_button(
                "🧪 Próbakutya hozzáadása"
            )

        if submitted:

            if not name.strip():

                st.error(
                    "Add meg a kutya nevét!"
                )

            else:

                try:

                    image_data = process_image(
                        image_file
                    )

                    st.session_state.demo_dogs.insert(
                        0,
                        {
                            "id": None,
                            "name": name.strip(),
                            "size": size,
                            "energy_level": energy,
                            "needs_garden": garden,
                            "kid_friendly": kids,
                            "experience_required": exp,
                            "shelter_name": shelter.strip() or "Nincs megadva",
                            "shelter_contact": contact.strip() or "Nincs megadva",
                            "image_data": image_data
                        }
                    )

                    st.success(
                        f"{name} sikeresen hozzáadva!"
                    )

                except Exception as e:

                    st.error(
                        f"Feltöltési hiba: {e}"
                    )

    st.divider()

    st.subheader(
        "🔍 Demó párosítás"
    )

    col1, col2 = st.columns(2)

    with col1:

        housing = st.selectbox(
            "Gazdi lakóhelye",
            ("Lakás", "Kertes ház"),
            key="demo_housing"
        )

        work = st.slider(
            "Napi távol töltött órák",
            0, 12, 4,
            key="demo_work"
        )

    with col2:

        garden = st.checkbox(
            "Van saját kertje",
            key="demo_garden"
        )

        kids = st.checkbox(
            "Van kisgyermeke",
            key="demo_kids"
        )

        exp = st.checkbox(
            "Tapasztalt kutyatartó",
            key="demo_exp"
        )

    if st.button(
        "🚀 Demó párosítás indítása",
        type="primary",
        use_container_width=True
    ):

        matches = find_matches(
            st.session_state.demo_dogs,
            housing,
            work,
            garden,
            kids,
            exp
        )

        display_matches(matches)
# =====================================================
# 14. ADMIN BEJELENTKEZÉS
# =====================================================

def render_admin_login():

    password = os.getenv(
        "OWNER_ADMIN_PASSWORD",
        ""
    )

    if not password:

        st.session_state.admin_logged_in = False
        st.error(
            "Nincs beállítva az OWNER_ADMIN_PASSWORD titok!"
        )

        return False

    with st.form("admin_login_form"):

        password_input = st.text_input(
            "Tulajdonosi adminjelszó",
            type="password"
        )

        submitted = st.form_submit_button(
            "🔓 Bejelentkezés"
        )

    if submitted:

        if password_input and hmac.compare_digest(
            password_input,
            password
        ):

            st.session_state.admin_logged_in = True
            st.session_state.owner_auth_fingerprint = hashlib.sha256(password.encode("utf-8")).hexdigest()
            st.rerun()

        else:

            st.error("Hibás jelszó!")

    return st.session_state.get(
        "admin_logged_in",
        False
    )


# =====================================================
# 15. MENHELYI ADMINISZTRÁCIÓ
# =====================================================

def render_admin_tab():

    st.header(
        "🔐 Tulajdonosi admin"
    )

    if not st.session_state.get(
        "admin_logged_in",
        False
    ):

        render_admin_login()
        return

    col1, col2 = st.columns((4, 1))

    with col1:

        st.success(
            "🔓 Sikeres bejelentkezés!"
        )

    with col2:

        if st.button("Kilépés"):

            st.session_state.admin_logged_in = False
            st.session_state.pop("owner_auth_fingerprint", None)
            st.rerun()
    st.divider()
    st.subheader("🧾 Számlázásra váró fizetések")

    try:
        with database_connection() as conn:
            with conn.cursor() as cur:
                cur.execute("""
                    SELECT
                        s.shelter_name,
                        p.amount_total / 100.0,
                        p.created_at,
                        p.invoice_status,
                        s.legal_name,
                        s.tax_number,
                        s.registration_number,
                        s.registered_address,
                        s.billing_address,
                        s.email,
                    p.checkout_session_id
                    FROM public.stripe_payments p
                    JOIN public.shelter_accounts s
                        ON s.id = p.account_id
                    WHERE p.invoice_status = 'pending'
                      AND starts_with(
                          p.checkout_session_id, 'cs_live_'
                      )
                    ORDER BY p.created_at DESC
                """)
                pending_invoices = cur.fetchall()

        if pending_invoices:
            st.dataframe(
                [
                    {
                        "Menhely": row[0],
                        "Összeg (Ft)": float(row[1]),
                        "Fizetés időpontja": row[2],
                        "Állapot": "Számlázásra vár",
                        "Hivatalos szervezeti név": row[4],
                        "Adószám": row[5],
                        "Nyilvántartási szám": row[6],
                        "Székhely": row[7],
                        "Számlázási cím": row[8],
                        "E-mail": row[9]
                    }
                    for row in pending_invoices
                ],
                use_container_width=True
            )
            st.subheader("Számla rögzítése")

            for payment in pending_invoices:
                session_id = payment[10]

                with st.expander(
                    f"{payment[0]} – {payment[1]:.0f} Ft – {payment[2]}"
                ):
                    with st.form(key=f"invoice_form_{session_id}"):
                        invoice_number = st.text_input(
                            "Kiállított számla sorszáma"
                        )

                        submitted = st.form_submit_button(
                            "Számlázva"
                        )

                    if submitted:
                        if not invoice_number.strip():
                            st.warning("Add meg a számlaszámot!")
                        else:
                            try:
                                with database_connection() as conn:
                                    with conn.cursor() as cur:
                                        cur.execute("""
                                            UPDATE public.stripe_payments
                                            SET invoice_status = 'invoiced',
                                                invoice_number = %s,
                                                invoiced_at = NOW()
                                            WHERE checkout_session_id = %s
                                              AND invoice_status = 'pending'
                                              AND starts_with(
                                                  checkout_session_id,
                                                  'cs_live_'
                                              )
                                        """, (
                                            invoice_number.strip(),
                                            session_id
                                        ))
                                        updated = cur.rowcount
                                    conn.commit()

                                if updated == 1:
                                    st.rerun()
                                else:
                                    st.warning("A fizetés már nem vár számlázásra.")
                            except Exception:
                                st.error("A számla rögzítése sikertelen. Ellenőrizd a számlaszámot.")
        else:
            st.info("Nincs számlázásra váró fizetés.")

    except Exception:
        st.error("A fizetések listája nem tölthető be.")

    st.divider()
    st.subheader(
        "➕ Új kutya felvétele"
    )

    with st.form(
        "admin_dog_form",
        clear_on_submit=True
    ):

        name = st.text_input(
            "Kutya neve"
        )

        shelter = st.text_input(
            "Menhely neve"
        )

        contact = st.text_input(
            "Elérhetőség"
        )

        size = st.selectbox(
            "Kutya mérete",
            (
                "Kicsi (S)",
                "Közepes (M)",
                "Nagy (L)"
            )
        )

        energy = st.slider(
            "Energiaszint",
            1, 5, 3
        )

        image_file = st.file_uploader(
            "Kutya fotója",
            type=["jpg", "jpeg", "png"],
            key="admin_image"
        )

        garden = st.checkbox(
            "Kizárólag kertes házba költözhet"
        )

        kids = st.checkbox(
            "Gyerekbarát"
        )

        exp = st.checkbox(
            "Tapasztalt gazdit igényel"
        )

        submitted = st.form_submit_button(
            "💾 Kutya mentése",
            use_container_width=True
        )

    if submitted:

        if not name.strip():

            st.error(
                "Add meg a kutya nevét!"
            )

        else:

            try:

                image_data = process_image(
                    image_file
                )

                save_dog(
                    name.strip(),
                    size,
                    energy,
                    garden,
                    kids,
                    exp,
                    shelter.strip(),
                    contact.strip(),
                    image_data
                )

                st.success(
                    f"{name} sikeresen elmentve!"
                )

                st.rerun()

            except Exception as e:

                st.error(
                    f"Mentési hiba: {e}"
                )

    st.divider()

    st.subheader(
        "🐾 Feltöltött kutyák"
    )

    try:

        dogs = get_all_dogs()

    except Exception as e:

        st.error(
            f"Adatbázis hiba: {e}"
        )

        return

    if not dogs:

        st.info(
            "Nincs még feltöltött kutya."
        )

        return

    for dog in dogs:

        with st.container(border=True):

            col1, col2 = st.columns((3, 1))

            with col1:

                st.write(
                    f"🐾 **{dog['name']}**"
                )

                st.caption(
                    f"{dog['shelter_name']} | {dog['size']}"
                )

            with col2:

                if st.button(
                    "🗑️ Törlés",
                    key=f"delete_{dog['id']}"
                ):

                    st.session_state.confirm_delete = dog["id"]

            if st.session_state.get(
                "confirm_delete"
            ) == dog["id"]:

                st.warning(
                    f"Biztosan törlöd {dog['name']} adatlapját?"
                )

                yes, no = st.columns(2)

                with yes:

                    if st.button(
                        "Igen, törlés",
                        key=f"confirm_{dog['id']}"
                    ):

                        try:

                            deleted = delete_dog(
                                dog["id"]
                            )

                            st.session_state.confirm_delete = None

                            if deleted:

                                st.success(
                                    "Kutya sikeresen törölve!"
                                )

                            else:

                                st.warning(
                                    "A kutya már nem található."
                                )

                            st.rerun()

                        except Exception as e:

                            st.error(
                                f"Törlési hiba: {e}"
                            )

                with no:

                    if st.button(
                        "Mégsem",
                        key=f"cancel_{dog['id']}"
                    ):

                        st.session_state.confirm_delete = None
                        st.rerun()



# =====================================================
# MENHELYI FIÓKOK – REGISZTRÁCIÓ ÉS JÓVÁHAGYÁS
# =====================================================

def init_shelter_accounts():
    # Külön tábla: a meglévő dogs tábla nem módosul.
    with database_connection() as conn:
        with conn.cursor() as cursor:
            cursor.execute("""
                CREATE TABLE IF NOT EXISTS shelter_accounts (
                    id SERIAL PRIMARY KEY,
                    shelter_name TEXT NOT NULL,
                    contact_name TEXT NOT NULL,
                    email TEXT NOT NULL UNIQUE,
                    phone TEXT,
                    password_hash TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'pending'
                        CHECK (status IN ('pending', 'approved', 'rejected')),
                    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                )
            """)


def init_shelter_dog_ownership():
    """Existing dogs stay unassigned (NULL); only new shelter uploads get an owner."""
    with database_connection() as conn:
        with conn.cursor() as cursor:
            cursor.execute("""
                ALTER TABLE dogs
                ADD COLUMN IF NOT EXISTS shelter_account_id INTEGER
                REFERENCES shelter_accounts(id) ON DELETE RESTRICT
            """)
            cursor.execute("""
                CREATE INDEX IF NOT EXISTS idx_dogs_shelter_account_id
                ON dogs (shelter_account_id)
            """)



def get_approved_shelter(account_id):
    if not isinstance(account_id, int) or isinstance(account_id, bool):
        return None

    expire_shelter_plus()
    with database_connection() as conn:
        with conn.cursor() as cursor:
            cursor.execute("""
                SELECT id, shelter_name,
                       COALESCE(NULLIF(phone, ''), email),
                       plan, plus_expires_at
                FROM shelter_accounts
                WHERE id = %s
                  AND status = 'approved'
            """, (account_id,))

            return cursor.fetchone()



def get_shelter_dogs(account_id):
    with database_connection() as conn:
        with conn.cursor() as cursor:
            cursor.execute("""
                SELECT d.id, d.name, d.size, d.energy_level,
                       d.needs_garden, d.kid_friendly, d.experience_required,
                       d.shelter_name, d.shelter_contact, d.image_data,
                       d.age_months, d.city, d.county,
                       d.latitude, d.longitude
                FROM dogs AS d
                JOIN shelter_accounts AS s ON s.id = d.shelter_account_id
                WHERE s.id = %s AND s.status = 'approved'
                ORDER BY d.id DESC
            """, (account_id,))
            return [dict(zip((
                'id', 'name', 'size', 'energy_level', 'needs_garden',
                'kid_friendly', 'experience_required', 'shelter_name',
                'shelter_contact', 'image_data',
                'age_months', 'city', 'county',
                'latitude', 'longitude'), row)) for row in cursor.fetchall()]


def save_shelter_dog(account_id, name, size, energy, garden, kids, exp,
                     image_data, age_months=None, city=None, county=None,
                     latitude=None, longitude=None):
    with database_connection() as conn:
        with conn.cursor() as cursor:
            cursor.execute("""
                INSERT INTO dogs
                    (name, size, energy_level, needs_garden, kid_friendly,
                     experience_required, shelter_name, shelter_contact,
                     image_data, shelter_account_id,
                     age_months, city, county, latitude, longitude)
                SELECT %s, %s, %s, %s, %s, %s,
                       s.shelter_name, COALESCE(NULLIF(s.phone, ''), s.email),
                       %s, s.id,
                       %s, %s, %s, %s, %s
                FROM shelter_accounts AS s
                WHERE s.id = %s AND s.status = 'approved'
                RETURNING id
            """, (
                name, size, energy, garden, kids, exp,
                image_data, age_months, city, county,
                latitude, longitude, account_id
            ))
            return cursor.fetchone() is not None


def update_shelter_dog(account_id, dog_id, name, size, energy, garden, kids, exp,
                       new_image_data=None, age_months=None, city=None,
                       county=None, latitude=None, longitude=None,
                       update_details=False):
    with database_connection() as conn:
        with conn.cursor() as cursor:
            cursor.execute("""
                UPDATE dogs AS d
                SET name = %s, size = %s, energy_level = %s,
                    needs_garden = %s, kid_friendly = %s,
                    experience_required = %s,
                    image_data = COALESCE(%s, d.image_data),
                    age_months = CASE WHEN %s THEN %s ELSE d.age_months END,
                    city = CASE WHEN %s THEN %s ELSE d.city END,
                    county = CASE WHEN %s THEN %s ELSE d.county END,
                    latitude = CASE WHEN %s THEN %s ELSE d.latitude END,
                    longitude = CASE WHEN %s THEN %s ELSE d.longitude END
                WHERE d.id = %s AND d.shelter_account_id = %s
                  AND EXISTS (
                      SELECT 1 FROM shelter_accounts AS s
                      WHERE s.id = %s AND s.status = 'approved'
                  )
            """, (
                name, size, energy, garden, kids, exp, new_image_data,
                update_details, age_months,
                update_details, city,
                update_details, county,
                update_details, latitude,
                update_details, longitude,
                dog_id, account_id, account_id
            ))
            return cursor.rowcount == 1


def delete_shelter_dog(account_id, dog_id):
    with database_connection() as conn:
        with conn.cursor() as cursor:
            cursor.execute("""
                DELETE FROM dogs AS d
                WHERE d.id = %s AND d.shelter_account_id = %s
                  AND EXISTS (
                      SELECT 1 FROM shelter_accounts AS s
                      WHERE s.id = %s AND s.status = 'approved'
                  )
            """, (dog_id, account_id, account_id))
            return cursor.rowcount == 1

def set_shelter_dog_featured(account_id, dog_id, featured):
    with database_connection() as conn:
        with conn.cursor() as cursor:
            cursor.execute("""
                SELECT status, plan,
                       plus_expires_at > NOW()
                FROM shelter_accounts
                WHERE id = %s
                FOR UPDATE
            """, (account_id,))

            account = cursor.fetchone()

            if not account or account[0] != 'approved':
                return False

            if featured:
                if account[1] != 'plus' or not account[2]:
                    return False

                cursor.execute("""
                    SELECT COUNT(*)
                    FROM dogs
                    WHERE shelter_account_id = %s
                    AND is_featured = TRUE
                    AND id <> %s
                """, (account_id, dog_id))

                if cursor.fetchone()[0] >= 5:
                    return False

            cursor.execute("""
                UPDATE dogs
                SET is_featured = %s
                WHERE id = %s
                AND shelter_account_id = %s
            """, (featured, dog_id, account_id))

            return cursor.rowcount == 1
def hash_shelter_password(password):
    salt = os.urandom(16)
    iterations = 600000
    digest = hashlib.pbkdf2_hmac('sha256', password.encode('utf-8'), salt, iterations)
    return f"pbkdf2_sha256${iterations}${salt.hex()}${digest.hex()}"


def verify_shelter_password(password, stored):
    try:
        algorithm, count, salt_hex, digest_hex = stored.split('$')
        if algorithm != 'pbkdf2_sha256':
            return False
        candidate = hashlib.pbkdf2_hmac(
            'sha256', password.encode('utf-8'), bytes.fromhex(salt_hex), int(count)
        )
        return hmac.compare_digest(candidate, bytes.fromhex(digest_hex))
    except (ValueError, TypeError):
        return False

def change_shelter_password(account_id, old_password, new_password):
    with database_connection() as conn:
        with conn.cursor() as cursor:
            cursor.execute("""
                SELECT password_hash
                FROM shelter_accounts
                WHERE id = %s AND status = 'approved'
                FOR UPDATE
            """, (account_id,))

            account = cursor.fetchone()

            if not account:
                return False

            if not verify_shelter_password(old_password, account[0]):
                return False

            new_hash = hash_shelter_password(new_password)

            cursor.execute("""
                UPDATE shelter_accounts
                SET password_hash = %s
                WHERE id = %s AND status = 'approved'
            """, (new_hash, account_id))

            conn.commit()
            return cursor.rowcount == 1
def register_shelter(
    shelter, contact, email, phone, password,
    legal_name=None,
    tax_number=None,
    registration_number=None,
    registered_address=None,
    billing_address=None
):
    with database_connection() as conn:
        with conn.cursor() as cursor:
            cursor.execute("""
                INSERT INTO public.shelter_accounts
                    (shelter_name, contact_name, email,
                     phone, password_hash, legal_name,
                     tax_number, registration_number,
                     registered_address, billing_address)
                VALUES (%s, %s, %s, %s, %s,
                        %s, %s, %s, %s, %s)
                ON CONFLICT (email) DO NOTHING
                RETURNING id
            """, (
                shelter, contact, email,
                phone or None,
                hash_shelter_password(password),
                legal_name,
                tax_number,
                registration_number,
                registered_address,
                billing_address
            ))
            return cursor.fetchone() is not None

def register_adopter(full_name, email, password):
    full_name = full_name.strip()
    email = email.strip().lower()

    if not full_name or len(full_name) > 200:
        raise ValueError("Érvénytelen név.")

    if len(email) > 254 or not re.fullmatch(
        r"[^@\s]+@[^@\s]+\.[^@\s]+", email
    ):
        raise ValueError("Érvénytelen e-mail-cím.")

    if not 12 <= len(password) <= 128:
        raise ValueError("A jelszó 12–128 karakter legyen.")

    password_hash = hash_shelter_password(password)
    token = secrets.token_urlsafe(32)
    token_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()
    with database_connection() as conn:
        with conn.cursor() as cursor:
            cursor.execute("""
                INSERT INTO public.adopter_accounts
                    (full_name, email, password_hash,
                     status, email_verified,
                     verification_token_hash,
                     verification_expires_at)
                    VALUES (%s, %s, %s, 'pending', FALSE,
                            %s, NOW() + INTERVAL '24 hours')
                ON CONFLICT (email) DO NOTHING
                RETURNING id
                """, (full_name, email, password_hash, token_hash))

            created = cursor.fetchone() is not None
            conn.commit()
    if created:
        verification_link = (
            "https://mancsparosito.nexthub.hu/"
            f"?verify_adopter={token}"
        )

        send_email(
            email,
            "Mancspárosító – E-mail-cím hitelesítése",
            f"Kedves {full_name}!\n\n"
            "Köszönjük a regisztrációdat!\n\n"
            "Az e-mail-címed hitelesítéséhez kattints az alábbi linkre:\n\n"
            f"{verification_link}\n\n"
            "A link 24 óráig érvényes.\n\n"
            "Üdvözlettel:\n"
            "A Mancspárosító csapata"
        )

    return created

def verify_adopter_email(token):
    if not token or len(token) > 128:
        return False

    token_hash = hashlib.sha256(
        token.encode("utf-8")
    ).hexdigest()

    with database_connection() as conn:
        with conn.cursor() as cursor:
            cursor.execute("""
                UPDATE public.adopter_accounts
                SET email_verified = TRUE, status = 'active',
                    verification_token_hash = NULL,
                    verification_expires_at = NULL
                WHERE verification_token_hash = %s
                  AND verification_expires_at > NOW()
                  AND email_verified = FALSE
                  AND status = 'pending'
                RETURNING id
            """, (token_hash,))

            verified = cursor.fetchone() is not None
            conn.commit()
            return verified
def request_shelter_password_reset(email):
    email = email.strip().lower()
    if not email or len(email) > 254:
        return

    token = secrets.token_urlsafe(32)
    token_hash = hashlib.sha256(
        token.encode("utf-8")
    ).hexdigest()

    with database_connection() as conn:
        with conn.cursor() as cursor:
            cursor.execute("""
                UPDATE public.shelter_accounts
                SET password_reset_token_hash = %s,
                    password_reset_expires_at =
                        NOW() + INTERVAL '30 minutes'
                WHERE email = %s
                  AND status = 'approved'
                  AND (
                      password_reset_expires_at IS NULL
                      OR password_reset_expires_at
                         <= NOW() + INTERVAL '29 minutes'
                  )
                RETURNING id
            """, (token_hash, email))

            created = cursor.fetchone() is not None
            conn.commit()

    if created:
        reset_link = (
            "https://mancsparosito.nexthub.hu/"
            f"?reset_shelter={token}"
        )

        send_email(
            email,
            "Mancspárosító - Menhelyi jelszó visszaállítása",
            "Kedves Menhelyi Partner!\n\n"
            "Az új jelszó beállításához kattints "
            "az alábbi linkre:\n\n"
            f"{reset_link}\n\n"
            "A link 30 percig érvényes, "
            "és csak egyszer használható.\n\n"
            "Ha nem te kérted a jelszó "
            "visszaállítását, hagyd figyelmen "
            "kívül ezt a levelet.\n\n"
            "Üdvözlettel:\n"
            "A Mancspárosító csapata"
        )


def reset_shelter_password(token, new_password):
    if not token or len(token) > 256:
        return False

    if not 12 <= len(new_password) <= 128:
        return False

    token_hash = hashlib.sha256(
        token.encode("utf-8")
    ).hexdigest()

    password_hash = hash_shelter_password(
        new_password
    )

    with database_connection() as conn:
        with conn.cursor() as cursor:
            cursor.execute("""
                UPDATE public.shelter_accounts
                SET password_hash = %s,
                    password_reset_token_hash = NULL,
                    password_reset_expires_at = NULL
                WHERE password_reset_token_hash = %s
                  AND password_reset_expires_at > NOW()
                  AND status = 'approved'
                RETURNING id
            """, (password_hash, token_hash))

            updated = cursor.fetchone() is not None
            conn.commit()
            return updated
def request_adopter_password_reset(email):
    email = email.strip().lower()
    if not email or len(email) > 254:
        return

    token = secrets.token_urlsafe(32)
    token_hash = hashlib.sha256(
        token.encode("utf-8")
    ).hexdigest()

    with database_connection() as conn:
        with conn.cursor() as cursor:
            cursor.execute("""
                UPDATE public.adopter_accounts
                SET password_reset_token_hash = %s,
                    password_reset_expires_at =
                        NOW() + INTERVAL '30 minutes'
                WHERE email = %s
                  AND status = 'active'
                  AND email_verified = TRUE
                  AND (
                      password_reset_expires_at IS NULL
                      OR password_reset_expires_at
                         <= NOW() + INTERVAL '29 minutes'
                  )
                RETURNING id
            """, (token_hash, email))

            created = cursor.fetchone() is not None
            conn.commit()

    if created:
        reset_link = (
            "https://mancsparosito.nexthub.hu/"
            f"?reset_adopter={token}"
        )

        send_email(
            email,
            "Mancspárosító - Jelszó visszaállítása",
            "Kedves Gazdijelölt!\n\n"
            "Az új jelszó beállításához kattints "
            "az alábbi linkre:\n\n"
            f"{reset_link}\n\n"
            "A link 30 percig érvényes, "
            "és csak egyszer használható.\n\n"
            "Ha nem te kérted a jelszó "
            "visszaállítását, hagyd figyelmen "
            "kívül ezt a levelet.\n\n"
            "Üdvözlettel:\n"
            "A Mancspárosító csapata"
        )


def reset_adopter_password(token, new_password):
    if not token or len(token) > 128:
        return False

    if not 12 <= len(new_password) <= 128:
        return False

    token_hash = hashlib.sha256(
        token.encode("utf-8")
    ).hexdigest()

    password_hash = hash_shelter_password(
        new_password
    )

    with database_connection() as conn:
        with conn.cursor() as cursor:
            cursor.execute("""
                UPDATE public.adopter_accounts
                SET password_hash = %s,
                    password_reset_token_hash = NULL,
                    password_reset_expires_at = NULL
                WHERE password_reset_token_hash = %s
                  AND password_reset_expires_at > NOW()
                  AND status = 'active'
                  AND email_verified = TRUE
                RETURNING id
            """, (password_hash, token_hash))

            updated = cursor.fetchone() is not None
            conn.commit()
            return updated
def authenticate_adopter(email, password):
    email = email.strip().lower()

    if not email or not password or len(password) > 128:
        return None

    with database_connection() as conn:
        with conn.cursor() as cursor:
            cursor.execute("""
                SELECT id, full_name, email, password_hash
                FROM public.adopter_accounts
                WHERE email = %s
                  AND status = 'active'
                  AND email_verified = TRUE
            """, (email,))

            account = cursor.fetchone()

    if account is None:
        return None

    if not verify_shelter_password(password, account[3]):
        return None

    return {
        "id": account[0],
        "full_name": account[1],
        "email": account[2]
    }

def get_adopter_profile():
    account = st.session_state.get("adopter_account")
    if not account:
        return None

    with database_connection() as conn:
        with conn.cursor() as cursor:
            cursor.execute("""
                SELECT p.housing, p.work_hours,
                       p.has_garden, p.has_kids, p.experienced
                FROM public.adopter_profiles p
                JOIN public.adopter_accounts a
                    ON a.id = p.account_id
                WHERE p.account_id = %s
                    AND a.status = 'active'
                    AND a.email_verified = TRUE
            """, (account["id"],))
            return cursor.fetchone()


def save_adopter_profile(housing, work_hours,
                         has_garden, has_kids, experienced):
    account = st.session_state.get("adopter_account")
    if not account:
        return False

    with database_connection() as conn:
        with conn.cursor() as cursor:
            cursor.execute("""
                INSERT INTO public.adopter_profiles
                    (account_id, housing, work_hours,
                     has_garden, has_kids, experienced)
                SELECT id, %s, %s, %s, %s, %s
                FROM public.adopter_accounts
                WHERE id = %s
                    AND status = 'active'
                    AND email_verified = TRUE
                ON CONFLICT (account_id) DO UPDATE SET
                    housing = EXCLUDED.housing,
                    work_hours = EXCLUDED.work_hours,
                    has_garden = EXCLUDED.has_garden,
                    has_kids = EXCLUDED.has_kids,
                    experienced = EXCLUDED.experienced,
                    updated_at = NOW()
                RETURNING account_id
            """, (housing, work_hours, has_garden,
                  has_kids, experienced, account["id"]))
            saved = cursor.fetchone() is not None
            conn.commit()
            return saved



def render_adopter_profile():
    account = st.session_state.get("adopter_account")
    if not account:
        return

    st.subheader("🐾 Saját gazdijelölti profilom")

    try:
        profile = get_adopter_profile()
    except Exception:
        st.error("A profil betöltése nem sikerült.")
        return

    if profile is None:
        profile = ("Lakás", 8, False, False, False)

    with st.form(f"adopter_profile_{account['id']}"):
        housing = st.selectbox(
            "Lakóhely típusa",
            ["Lakás", "Kertes ház"],
            index=0 if profile[0] == "Lakás" else 1
        )

        work_hours = st.slider(
            "Napi távol töltött órák",
            0, 12, int(profile[1])
        )

        has_garden = st.checkbox(
            "Van saját, biztonságos kertem",
            value=bool(profile[2])
        )

        has_kids = st.checkbox(
            "Van kisgyermek a családban",
            value=bool(profile[3])
        )

        experienced = st.checkbox(
            "Tapasztalt kutyatartó vagyok",
            value=bool(profile[4])
        )

        submitted = st.form_submit_button(
            "💾 Profil mentése"
        )

    if submitted:
        try:
            if save_adopter_profile(
                housing, work_hours,
                has_garden, has_kids, experienced
            ):
                st.success("A profilod sikeresen mentésre került!")
            else:
                st.error("A profil mentése nem sikerült.")
        except Exception:
            st.error("Átmeneti rendszerhiba. Próbáld újra később.")

def create_adoption_application(dog_id, message, consent):
    account = st.session_state.get("adopter_account")

    if not account or not consent:
        return False

    message = (message or "").strip()

    if len(message) > 2000:
        return False

    with database_connection() as conn:
        with conn.cursor() as cursor:
            cursor.execute("""
                INSERT INTO public.adoption_applications (
                    adopter_account_id,
                    dog_id,
                    shelter_account_id,
                    message,
                    consent_at
                )
                SELECT
                    a.id,
                    d.id,
                    s.id,
                    %s,
                    NOW()
                FROM public.dogs d
                JOIN public.shelter_accounts s
                    ON s.id = d.shelter_account_id
                JOIN public.adopter_accounts a
                    ON a.id = %s
                WHERE d.id = %s
                    AND s.status = 'approved'
                    AND a.status = 'active'
                    AND a.email_verified = TRUE
                ON CONFLICT DO NOTHING
                RETURNING id
            """, (message, account["id"], dog_id))

            result = cursor.fetchone()

        conn.commit()

    return result is not None


def render_adoption_form(dog):
    account = st.session_state.get("adopter_account")
    dog_id = dog.get("id")

    if not account or not dog_id:
        return

    with st.expander("🐾 Szeretném örökbe fogadni"):
        with st.form(
            key=f"adoption_{account['id']}_{dog_id}",
            clear_on_submit=True
        ):
            st.write(
                f"Jelentkezés: {dog.get('name', '')}"
            )

            message = st.text_area(
                "Üzenet a menhelynek (nem kötelező)",
                max_chars=2000
            )

            consent = st.checkbox(
                "Hozzájárulok, hogy a menhely megkapja "
                "a nevemet, e-mail-címemet, "
                "gazdijelölti profilomat és üzenetemet."
            )

            submitted = st.form_submit_button(
                "📩 Jelentkezés elküldése"
            )

            if submitted:
                if not consent:
                    st.warning(
                        "Kérjük, hagyd jóvá az adattovábbítást!"
                    )
                else:
                    try:
                        if create_adoption_application(
                            dog_id, message, consent
                        ):
                            st.success(
                                "Jelentkezésed sikeresen rögzítettük!"
                            )
                        else:
                            st.warning(
                                "Már van aktív jelentkezésed, "
                                "vagy a kutya jelenleg nem elérhető."
                            )
                    except Exception:
                        st.error(
                            "A jelentkezés mentése nem sikerült. "
                            "Próbáld újra később."
                        )



def render_adopter_matches():
    st.divider()
    st.subheader("🐾 Nekem ajánlott kutyák")

    account = st.session_state.get("adopter_account")

    if not account:
        return

    try:
        profile = get_adopter_profile()

        if profile is None:
            st.info("Először töltsd ki és mentsd el a profilodat!")
            return

        st.caption(
            "A mentett profilod alapján keresünk hozzád illő kutyákat."
        )
        st.markdown("### További keresési feltételek (opcionális)")

        age_filter = st.selectbox(
            "Kutya életkora",
            [
                "Bármilyen életkor",
                "Kölyök (1 év alatt)",
                "Fiatal (1-3 év)",
                "Felnőtt (3-8 év)",
                "Idős (8 éves kortól)",
                "Nem ismert"
            ],
            key="adopter_age_filter"
        )

        county_filter = st.selectbox(
            "Vármegye",
            [
                "Összes vármegye",
                "Budapest",
                "Baranya",
                "Bács-Kiskun",
                "Békés",
                "Borsod-Abaúj-Zemplén",
                "Csongrád-Csanád",
                "Fejér",
                "Győr-Moson-Sopron",
                "Hajdú-Bihar",
                "Heves",
                "Jász-Nagykun-Szolnok",
                "Komárom-Esztergom",
                "Nógrád",
                "Pest",
                "Somogy",
                "Szabolcs-Szatmár-Bereg",
                "Tolna",
                "Vas",
                "Veszprém",
                "Zala"
            ],
            key="adopter_county_filter"
        )

        city_filter = st.text_input(
            "Település",
            placeholder="Pl. Székesfehérvár",
            key="adopter_city_filter"
        )
        matches_key = f"show_adopter_matches_{account['id']}"

        if st.button(
            "🐕 Mutasd a hozzám illő kutyákat!",
            key="adopter_matches",
            type="primary",
            use_container_width=True
        ):
            st.session_state[matches_key] = True

        if st.session_state.get(matches_key, False):
            dogs = get_all_dogs(approved_only=True)
            filtered_dogs = []

            for dog in dogs:
                age = dog.get("age_months")

                if age_filter == "Nem ismert":
                    if age is not None:
                        continue

                elif age_filter != "Bármilyen életkor":
                    if age is None:
                        continue

                    if age_filter.startswith("Kölyök") and not (0 <= age < 12):
                        continue

                    if age_filter.startswith("Fiatal") and not (12 <= age < 36):
                        continue

                    if age_filter.startswith("Felnőtt") and not (36 <= age < 96):
                        continue

                    if age_filter.startswith("Idős") and age < 96:
                        continue

                if county_filter != "Összes vármegye":
                    if dog.get("county") != county_filter:
                        continue

                if city_filter.strip():
                    if city_filter.strip().casefold() not in (dog.get("city") or "").casefold():
                        continue

                filtered_dogs.append(dog)

            dogs = filtered_dogs

            if not dogs:
                st.info("A megadott szűrési feltételeknek nincs megfelelő kutya.")
                return
            matches = find_matches(
                dogs,
                profile[0],
                profile[1],
                bool(profile[2]),
                bool(profile[3]),
                bool(profile[4])
            )

            if not matches:
                st.warning("Sajnos nincs megfelelő kutyatalálat.")
                return

            st.success(f"🎉 {len(matches)} kutyát találtunk!")

            for score, dog in matches:
                render_dog_card(dog, score)
                render_adoption_form(dog)

    except Exception:
        st.error("Az ajánlások betöltése jelenleg nem sikerült.")



       
def render_adopter_applications():
    account = st.session_state.get("adopter_account")

    if not account:
        return

    st.divider()

    with st.expander("📋 Saját jelentkezéseim"):
        try:
            with database_connection() as conn:
                with conn.cursor() as cursor:
                    cursor.execute("""
                        SELECT
                            d.name,
                            s.shelter_name,
                            ap.status,
                            ap.created_at
                        FROM public.adoption_applications ap
                        JOIN public.dogs d
                            ON d.id = ap.dog_id
                        JOIN public.shelter_accounts s
                            ON s.id = ap.shelter_account_id
                        JOIN public.adopter_accounts a
                            ON a.id = ap.adopter_account_id
                        WHERE ap.adopter_account_id = %s
                            AND a.status = 'active'
                            AND a.email_verified = TRUE
                        ORDER BY ap.created_at DESC
                    """, (account["id"],))

                    applications = cursor.fetchall()

            if not applications:
                st.info("Még nincs örökbefogadási jelentkezésed.")
                return

            st.write(f"Jelentkezéseid száma: {len(applications)}")

            for dog_name, shelter_name, status, created_at in applications:
                with st.container(border=True):
                    st.write("🐶 Kutya:", dog_name)
                    st.write("🏠 Menhely:", shelter_name)

                    if created_at:
                        st.write("📅 Jelentkezés:", created_at.strftime("%Y.%m.%d."))

                    if status == "approved":
                        st.success("✅ Elfogadva")
                    elif status == "rejected":
                        st.error("❌ Elutasítva")
                    elif status == "pending":
                        st.info("⏳ Elbírálásra vár")
                    else:
                        st.write("Állapot:", {
                            "reviewing": "Elbírálás alatt",
                            "contacted": "Kapcsolatfelvétel megtörtént",
                            "adopted": "Örökbefogadva",
                            "withdrawn": "Visszavonva"
                        }.get(status, status))

        except Exception:
            st.error("A jelentkezések betöltése nem sikerült.")


 
def render_adopter_login():
    st.header("🔑 Gazdijelölti bejelentkezés")

    account = st.session_state.get("adopter_account")

    if account:
        st.success(f"Üdvözlünk, {account['full_name']}!")
        st.write(f"E-mail-cím: {account['email']}")
        render_adopter_profile()
        render_adopter_applications() 
        render_adopter_matches()
        if st.button("Kijelentkezés", key="adopter_logout"):
            st.session_state.pop("adopter_account", None)
            st.rerun()

        return

    with st.form("adopter_login_form", clear_on_submit=True):
        email = st.text_input("E-mail-cím", max_chars=254)
        password = st.text_input(
            "Jelszó",
            type="password",
            max_chars=128
        )
        submitted = st.form_submit_button("Bejelentkezés")

    if submitted:
        try:
            account = authenticate_adopter(email, password)

            if account:
                st.session_state["adopter_account"] = account
                st.rerun()
            else:
                st.error(
                    "Sikertelen bejelentkezés. "
                    "Ellenőrizd az adataidat és az e-mail-hitelesítést."
                )
        except Exception:
            st.error("Átmeneti rendszerhiba. Próbáld újra később.")

    st.divider()
    with st.expander("🔑 Elfelejtettem a jelszavam"):
        st.write(
            "Add meg a regisztrációkor használt "
            "e-mail-címedet."
        )

        with st.form(
            "adopter_password_reset_form",
            clear_on_submit=True
        ):
            reset_email = st.text_input(
                "E-mail-cím",
                max_chars=254,
                key="adopter_reset_email"
            )

            reset_submitted = st.form_submit_button(
                "📩 Jelszó-visszaállító link küldése"
            )

        if reset_submitted:
            if not reset_email.strip():
                st.warning("Add meg az e-mail-címedet.")
            else:
                try:
                    request_adopter_password_reset(
                        reset_email
                    )
                except Exception:
                    pass

                st.info(
                    "Ha az e-mail-címhez aktív fiók "
                    "tartozik, hamarosan megérkezhet "
                    "a jelszó-visszaállító link. "
                    "Ellenőrizd a Spam mappát is."
                )
def render_adopter_registration():
    st.header("🐾 Gazdijelölti regisztráció")
    st.info(
        "Regisztrálj, és találd meg a hozzád illő négylábú társadat!"
    )

    with st.form("adopter_registration_form", clear_on_submit=True):
        full_name = st.text_input("Teljes név *", max_chars=200)
        email = st.text_input("E-mail-cím *", max_chars=254)
        password = st.text_input(
            "Jelszó (legalább 12 karakter) *",
            type="password",
            max_chars=128
        )
        confirm = st.text_input(
            "Jelszó megerősítése *",
            type="password",
            max_chars=128
        )
        submitted = st.form_submit_button("Regisztráció")

    if submitted:
        if password != confirm:
            st.error("A két jelszó nem egyezik.")
        else:
            try:
                register_adopter(full_name, email, password)
                st.success(
                    "A kérés feldolgozása megtörtént. "
                    "A belépéshez e-mail-hitelesítés szükséges."
                )
            except ValueError as exc:
                st.error(str(exc))
            except Exception:
                st.error(
                    "A regisztráció jelenleg nem elérhető. "
                    "Kérjük, próbáld meg később!"
                )
                
                
def render_shelter_registration():
    if st.session_state.pop("shelter_registration_success", False):
        for key in list(st.session_state.keys()):
            if key.startswith("shelter_reg_"):
                st.session_state[key] = ""
        st.success("Jelentkezés rögzítve. A fiók jóváhagyásra vár.")

    st.header('🐾 Menhelyi regisztráció')
    st.info('A fiók csak a központi admin jóváhagyása után használható.')
    with st.form('shelter_registration_form', clear_on_submit=False):
        shelter = st.text_input('Menhely vagy szervezet neve *', max_chars=200, key="shelter_reg_name")
        contact = st.text_input('Kapcsolattartó neve *', max_chars=200, key="shelter_reg_contact")
        email = st.text_input('E-mail-cím *', max_chars=254, key="shelter_reg_email")
        phone = st.text_input('Telefonszám (nem kötelező)', max_chars=50, key="shelter_reg_phone")
        st.markdown("### Hivatalos szervezeti és számlázási adatok")
        legal_name = st.text_input("Hivatalos szervezeti név *", max_chars=200, key="shelter_reg_legal_name")
        tax_number = st.text_input("Adószám *", max_chars=20, key="shelter_reg_tax")
        registration_number = st.text_input("Nyilvántartási szám *", max_chars=50, key="shelter_reg_number")
        registered_address = st.text_input("Székhely *", max_chars=300, key="shelter_reg_address")
        billing_address = st.text_input("Számlázási cím (ha eltér a székhelytől)", max_chars=300, key="shelter_reg_billing")
        password = st.text_input('Jelszó (legalább 12 karakter) *', type='password', key="shelter_reg_password")
        confirm = st.text_input('Jelszó megerősítése *', type='password', key="shelter_reg_confirm")
        submit = st.form_submit_button('Jelentkezés elküldése')
    if submit:
        email = email.strip().lower()
        if not shelter.strip() or not contact.strip() or not re.fullmatch(r'[^\s@]+@[^\s@]+\.[^\s@]+', email):
            st.error('Add meg a szervezet nevét, a kapcsolattartót és egy érvényes e-mail-címet.')
        elif not all([
            legal_name.strip(),
            tax_number.strip(),
            registration_number.strip(),
            registered_address.strip()
        ]):
            st.error("Minden kötelező szervezeti adatot adj meg!")
        elif not re.fullmatch(r"[0-9]{8}-[0-9]-[0-9]{2}", tax_number.strip()):
            st.error("Az adószám formátuma: 12345678-1-12.")

        elif len(password) < 12 or password != confirm:
            st.error('A jelszavaknak egyezniük kell, és legalább 12 karakter hosszúnak kell lenniük.')
        else:
            try:
                
                created = register_shelter(
                    shelter.strip(),
                    contact.strip(),
                    email,
                    phone.strip(),
                    password,
                    legal_name=legal_name.strip(),
                    tax_number=tax_number.strip(),
                    registration_number=registration_number.strip(),
                    registered_address=registered_address.strip(),
                    billing_address=billing_address.strip() or registered_address.strip()
                )
                if created:
                    st.success('Jelentkezés rögzítve. A fiók jóváhagyásra vár.')

                    send_email(
                        os.getenv("ADMIN_EMAIL"),
                        "Mancspárosító – Új menhelyi regisztráció",
                        f"Új menhely jelentkezett!\n\n"
                        f"Menhely: {shelter.strip()}\n"
                        f"Kapcsolattartó: {contact.strip()}\n"
                        f"E-mail: {email}\n\n"
                        "A jelentkezés jóváhagyásra vár.\n"
                        "https://mancsparosito.nexthub.hu/"
                    )

                    send_email(
                        email,
                        "Mancspárosító – Sikeres regisztráció",
                        f"Kedves {contact.strip()}!\n\n"
                        "Köszönjük a regisztrációt!\n"
                        "Jelentkezésed jóváhagyásra vár.\n"
                        "A jóváhagyás után e-mailben értesítünk.\n\n"
                        "Üdvözlettel:\n"
                        "A Mancspárosító csapata"
                    )
                    st.session_state["shelter_registration_success"] = True
                    st.rerun()
                else:
                    st.warning('Ezzel az e-mail-címmel már létezik jelentkezés.')
            except Exception:
                st.error('A regisztráció most nem sikerült. Kérjük, próbáld újra később.')
def update_adoption_application(application_id, new_status):
    account_id = st.session_state.get("shelter_account_id")

    if not account_id:
        return False

    if new_status not in ("approved", "rejected"):
        return False

    with database_connection() as conn:
        with conn.cursor() as cursor:
            cursor.execute("""
                UPDATE public.adoption_applications AS ap
                SET status = %s
                WHERE ap.id = %s
                  AND ap.shelter_account_id = %s
                  AND ap.status = 'pending'
                  AND ap.consent_at IS NOT NULL
                  AND EXISTS (
                      SELECT 1
                      FROM public.shelter_accounts s
                      JOIN public.dogs d
                        ON d.shelter_account_id = s.id
                      WHERE s.id = ap.shelter_account_id
                        AND s.status = 'approved'
                        AND d.id = ap.dog_id
                  )
                RETURNING ap.id,
    (SELECT a.email
     FROM public.adopter_accounts a
     WHERE a.id = ap.adopter_account_id),
    (SELECT d.name
     FROM public.dogs d
     WHERE d.id = ap.dog_id)
            """, (new_status, application_id, account_id))

            result = cursor.fetchone()

        conn.commit()

    if result is None:
        return False

    _, recipient, dog_name = result

    if new_status == "approved":
        subject = "Mancspárosító - Jelentkezésed elfogadva"
        body = (
            "Kedves Gazdijelölt!\n\n"
            f"Örömmel értesítünk, hogy a menhely elfogadta "
            f"a(z) {dog_name} kutyára benyújtott jelentkezésedet.\n\n"
            "Ez még nem jelent végleges örökbefogadást. "
            "A további lépésekről egyeztess a menhellyel.\n\n"
            "Üdvözlettel:\n"
            "A Mancspárosító csapata"
        )
    else:
        subject = "Mancspárosító - Jelentkezésed elbírálása"
        body = (
            "Kedves Gazdijelölt!\n\n"
            f"Sajnálattal értesítünk, hogy a(z) {dog_name} "
            "kutyára benyújtott jelentkezésedet a menhely "
            "nem fogadta el.\n\n"
            "Ne add fel! Sok szeretetre vágyó kutya "
            "vár még gazdira a Mancspárosító oldalán.\n\n"
            "Üdvözlettel:\n"
            "A Mancspárosító csapata"
        )

    try:
        if not send_email(recipient, subject, body):
            print("A döntés mentve, az értesítés sikertelen.")
    except Exception:
        print("Hiba a döntési értesítés küldésekor.")

    return True


def render_shelter_applications():
    account_id = st.session_state.get("shelter_account_id")

    if not account_id:
        return

    with st.expander("📩 Beérkezett örökbefogadási jelentkezések"):
        try:
            with database_connection() as conn:
                with conn.cursor() as cursor:
                    cursor.execute("""
                        SELECT
                            ap.id,
                            d.name,
                            a.full_name,
                            a.email,
                            ap.message,
                            ap.status
                        FROM public.adoption_applications ap
                        JOIN public.dogs d
                            ON d.id = ap.dog_id
                        JOIN public.adopter_accounts a
                            ON a.id = ap.adopter_account_id
                        JOIN public.shelter_accounts s
                            ON s.id = ap.shelter_account_id
                        WHERE ap.shelter_account_id = %s
                            AND d.shelter_account_id = s.id
                            AND s.status = 'approved'
                            AND ap.consent_at IS NOT NULL
                        ORDER BY ap.id DESC
                    """, (account_id,))

                    applications = cursor.fetchall()

            if not applications:
                st.info("Még nincs beérkezett jelentkezés.")
                return

            st.success(f"Beérkezett jelentkezések: {len(applications)}")

            for application_id, dog_name, full_name, email, message, status in applications:
                with st.container(border=True):
                    st.write("🐶 Kutya:", dog_name)
                    st.write("👤 Gazdijelölt:", full_name)
                    st.write("📧 E-mail:", email)
                    st.write("💬 Üzenet:", message or "Nincs üzenet")
                    st.write("Állapot:", {
                        "pending": "Elbírálásra vár",
                        "approved": "Elfogadva",
                        "rejected": "Elutasítva"
                    }.get(status, status))
                    if status == "pending":
                        col1, col2 = st.columns(2)

                        with col1:
                            if st.button("✅ Elfogadás", key=f"approve_{application_id}"):
                                if update_adoption_application(application_id, "approved"):
                                    st.rerun()
                                else:
                                    st.warning("A jelentkezés nem módosítható.")

                        with col2:
                            if st.button("❌ Elutasítás", key=f"reject_{application_id}"):
                                if update_adoption_application(application_id, "rejected"):
                                    st.rerun()
                                else:
                                    st.warning("A jelentkezés nem módosítható.")
        except Exception:
            st.error("A jelentkezések betöltése nem sikerült.")
def render_shelter_login():
    st.header('🔑 Menhelyi belépés')
    account_id = st.session_state.get('shelter_account_id')
    if account_id:
        try:
            account = get_approved_shelter(account_id)
        except Exception:
            st.error('A menhelyi fiók ellenőrzése jelenleg nem sikerült.')
            return
        if not account:
            st.session_state.shelter_account_id = None
            st.warning('A menhelyi fiók már nem aktív. Jelentkezz be újra.')
            return
        if st.query_params.get("payment") == "success":
            st.info("Visszatértél a fizetési oldalról. A jóváírást a Stripe értesítése alapján ellenőrizzük. Ha szükséges, frissítsd az oldalt.")
        elif st.query_params.get("payment") == "cancel":
            st.info("A fizetési folyamat megszakadt.")
        st.success(f'Sikeres menhelyi bejelentkezés: {account[1]}')
        if st.button('Menhelyi kijelentkezés'):
            st.session_state.shelter_account_id = None
            st.rerun()
        render_shelter_applications()
        with st.expander("🔑 Jelszó módosítása"):
            with st.form("change_shelter_password_form"):
                old_password = st.text_input(
                    "Jelenlegi jelszó", type="password"
                )
                new_password = st.text_input(
                    "Új jelszó (legalább 12 karakter)", type="password"
                )
                confirm_password = st.text_input(
                    "Új jelszó megerősítése", type="password"
                )
                change_submit = st.form_submit_button("🔑 Jelszó módosítása")

                if change_submit:
                    if len(new_password) < 12:
                        st.error("Az új jelszónak legalább 12 karakteresnek kell lennie.")
                    elif new_password != confirm_password:
                        st.error("Az új jelszavak nem egyeznek.")
                    elif not old_password:
                        st.error("Add meg a jelenlegi jelszavadat.")
                    else:
                        try:
                            changed = change_shelter_password(
                                account_id, old_password, new_password
                            )
                            if changed:
                                st.success("A jelszó sikeresen megváltozott!")
                            else:
                                st.error("A jelenlegi jelszó hibás.")
                        except Exception:
                            st.error("A jelszómódosítás jelenleg nem sikerült.")

        render_shelter_dog_management(account)
        return
    with st.expander("🔑 Elfelejtett jelszó"):
        with st.form("shelter_forgot_password_form"):
            reset_email = st.text_input(
                "Regisztrált e-mail-cím",
                key="shelter_forgot_email",
                max_chars=254
            )

            reset_submit = st.form_submit_button(
                "Visszaállítási link küldése"
            )

        if reset_submit:
            if not reset_email.strip():
                st.warning("Add meg az e-mail-címedet.")
            else:
                try:
                    request_shelter_password_reset(reset_email)
                    st.success(
                        "Ha az e-mail-címhez jóváhagyott "
                        "menhelyi fiók tartozik, elküldtük "
                        "a jelszó-visszaállítási linket."
                    )
                except Exception:
                    st.error(
                        "A kérés feldolgozása nem sikerült. "
                        "Próbáld újra később."
                    )

    with st.form('shelter_login_form'):
        email = st.text_input('Regisztrált e-mail-cím')
        password = st.text_input('Jelszó', type='password')
        submit = st.form_submit_button('Belépés')
    if submit:
        try:
            with database_connection() as conn:
                with conn.cursor() as cursor:
                    cursor.execute('SELECT id, password_hash, status FROM shelter_accounts WHERE email = %s', (email.strip().lower(),))
                    account = cursor.fetchone()
            if not account or not verify_shelter_password(password, account[1]):
                st.error('Hibás e-mail-cím vagy jelszó.')
            elif account[2] != 'approved':
                st.warning('A fiók még nem kapott jóváhagyást, vagy elutasításra került.')
            else:
                st.session_state.shelter_account_id = account[0]
                st.rerun()
        except Exception:
            st.error('A bejelentkezés jelenleg nem érhető el.')

def render_shelter_dog_management(account):
    account_id, shelter_name, contact, plan, plus_expires_at = account

    from datetime import datetime, timezone

    plus_active = (
        plan == 'plus'
        and plus_expires_at is not None
        and plus_expires_at > datetime.now(timezone.utc)
    )

    if plus_active:
        st.success("⭐ Aktív előfizetés: Menhely Plusz")
        st.info(
            f"📅 Előfizetés lejárata: "
            f"{plus_expires_at.strftime('%Y.%m.%d.')}"
        )
    else:
        st.info("🐾 Jelenlegi csomag: Ingyenes")

        with st.expander("⭐ Ismerd meg a Menhely Plusz csomagot!"):
            st.markdown("### A Menhely Plusz előnyei")
            st.markdown("""
            - ⭐ 5 kutya kiemelése
            - 🔝 Előresorolás a keresőben
            - 📊 Bővített menhelyi statisztika
            - 🎯 Szabad kiemelések számlálója
            """)
            st.info("Segíts, hogy kutyáid hamarabb gazdira találjanak!")

            st.caption("Egyszeri fizetés, automatikus terhelés nélkül.")
            if st.button("⭐ Menhelyi Plusz aktiválása – 2990 Ft / 30 nap", key="request_plus"):
                try:
                    if not stripe.api_key or not stripe.api_key.startswith(("sk_test_", "rk_test_")) or not STRIPE_PRICE_ID:
                        raise ValueError("Missing live configuration")
                    price = stripe.Price.retrieve(STRIPE_PRICE_ID)
                    if price.livemode or not price.active or price.type != "one_time" or price.currency != "huf" or price.unit_amount != 299000:
                        raise ValueError("Invalid live price")
                    checkout_session = stripe.checkout.Session.create(
                        mode="payment",
                        line_items=[{"price": STRIPE_PRICE_ID, "quantity": 1}],
                        client_reference_id=str(account_id),
                        metadata={"account_id": str(account_id)},
                        adaptive_pricing={"enabled": False},
                        success_url="https://mancsparosito.nexthub.hu/?payment=success&session_id={CHECKOUT_SESSION_ID}",
                        cancel_url="https://mancsparosito.nexthub.hu/?payment=cancel"
                    )
                    st.link_button("💳 Tovább a biztonságos fizetéshez", checkout_session.url)
                except Exception:
                    st.error("A fizetés jelenleg nem indítható. Kérjük, próbáld újra később.")
    st.subheader("📊 Menhelyi statisztika")

    try:
        with database_connection() as conn:
            with conn.cursor() as cursor:
                cursor.execute("""
                    SELECT COUNT(*),
                           COUNT(*) FILTER (WHERE is_featured = TRUE)
                    FROM dogs
                    WHERE shelter_account_id = %s
                """, (account_id,))

                total_dogs, featured_dogs = cursor.fetchone()

        if plus_active:
            stat1, stat2, stat3 = st.columns(3)

            stat1.metric("🐕 Feltöltött kutyák", total_dogs)
            stat2.metric("⭐ Kiemelt kutyák", f"{featured_dogs} / 5")
            stat3.metric("🎯 Szabad kiemelések", max(0, 5 - featured_dogs))
        else:
            st.metric("🐕 Feltöltött kutyák", total_dogs)
            st.caption("További statisztikák a Menhely Plusz csomagban.")

    except Exception:
        st.warning("A statisztika jelenleg nem érhető el.")

    st.divider()
    st.subheader('🐾 Saját kutyáim')
    st.caption('Csak az ehhez a menhelyi fiókhoz tartozó kutyák jelennek meg itt. '
               'A korábban feltöltött, fiókhoz nem rendelt kutyák változatlanok maradnak.')

    with st.expander('➕ Új kutya feltöltése', expanded=True):
        with st.form('shelter_new_dog_form', clear_on_submit=True):
            name = st.text_input('Kutya neve *', max_chars=200, key='shelter_new_name')
            st.text_input('Menhely neve', value=shelter_name, disabled=True)
            st.text_input('Kapcsolat', value=contact, disabled=True)
            size = st.selectbox('Kutya mérete', ('Kicsi (S)', 'Közepes (M)', 'Nagy (L)'), key='shelter_new_size')
            energy = st.slider('Energiaszint', 1, 5, 3, key='shelter_new_energy')
            garden = st.checkbox('Kizárólag kertes házba költözhet', key='shelter_new_garden')
            kids = st.checkbox('Gyerekbarát', key='shelter_new_kids')
            exp = st.checkbox('Tapasztalt gazdit igényel', key='shelter_new_exp')            
            age_unknown = st.checkbox(
                'A kutya életkora nem ismert',
                value=True,
                key='shelter_new_age_unknown'
            )
            age_years = st.number_input(
                'Becsült életkor (év)',
                min_value=0, max_value=30, step=1,
                key='shelter_new_age_years'
            )
            age_months_extra = st.number_input(
                'Életkor (további hónapok)',
                min_value=0, max_value=11, step=1,
                key='shelter_new_age_months'
            )
            county = st.selectbox(
                'Vármegye',
                [
                    'Nincs megadva',
                    'Budapest',
                    'Baranya',
                    'Bács-Kiskun',
                    'Békés',
                    'Borsod-Abaúj-Zemplén',
                    'Csongrád-Csanád',
                    'Fejér',
                    'Győr-Moson-Sopron',
                    'Hajdú-Bihar',
                    'Heves',
                    'Jász-Nagykun-Szolnok',
                    'Komárom-Esztergom',
                    'Nógrád',
                    'Pest',
                    'Somogy',
                    'Szabolcs-Szatmár-Bereg',
                    'Tolna',
                    'Vas',
                    'Veszprém',
                    'Zala'
                ],
                key='shelter_new_county'
            )
            city = st.text_input(
                'A kutya tartózkodási helye (település)',
                max_chars=100,
                key='shelter_new_city'
            )
            image_file = st.file_uploader('Kutya fotója', type=['jpg', 'jpeg', 'png'], key='shelter_new_image')
            submitted = st.form_submit_button('💾 Kutya mentése')
        if submitted:
            if not name.strip():
                st.error('Add meg a kutya nevét!')
            else:
                try:
                    image_data = process_image(image_file)
                    if save_shelter_dog(
                        account_id, name.strip(), size, energy,
                        garden, kids, exp, image_data,
                        age_months=None if age_unknown else int(age_years * 12 + age_months_extra),
                        city=city.strip() or None,
                        county=None if county == 'Nincs megadva' else county
                    ):
                        st.success('A kutya sikeresen elmentve!')
                        st.rerun()
                    else:
                        st.error('A menhelyi fiók nem jogosult a feltöltésre.')
                except Exception as exc:
                    st.error('A mentés nem sikerült. Kérjük, próbáld újra később.')

    try:
        dogs = get_shelter_dogs(account_id)
    except Exception as exc:
        st.error('A saját kutyák lekérése nem sikerült.')
        return
    if not dogs:
        st.info('Még nem töltöttél fel kutyát ezzel a menhelyi fiókkal.')
        return

    for dog in dogs:
        dog_id = dog['id']
        with st.expander(f"🐕 {dog['name']} (#{dog_id})"):
            existing_image = decode_image(dog.get('image_data'))
            if existing_image:
                st.image(existing_image, width=220)
            with st.form(f'shelter_edit_form_{dog_id}'):
                name = st.text_input('Kutya neve', value=dog['name'], max_chars=200,
                                     key=f'shelter_edit_name_{dog_id}')
                sizes = ('Kicsi (S)', 'Közepes (M)', 'Nagy (L)')
                size = st.selectbox('Kutya mérete', sizes,
                                    index=sizes.index(dog['size']) if dog['size'] in sizes else 1,
                                    key=f'shelter_edit_size_{dog_id}')
                energy = st.slider('Energiaszint', 1, 5,
                                   int(dog['energy_level']) if dog['energy_level'] in range(1, 6) else 3,
                                   key=f'shelter_edit_energy_{dog_id}')
                garden = st.checkbox('Kizárólag kertes házba költözhet',
                                     value=bool(dog['needs_garden']), key=f'shelter_edit_garden_{dog_id}')
                kids = st.checkbox('Gyerekbarát', value=bool(dog['kid_friendly']),
                                   key=f'shelter_edit_kids_{dog_id}')
                exp = st.checkbox('Tapasztalt gazdit igényel',
                                  value=bool(dog['experience_required']), key=f'shelter_edit_exp_{dog_id}')                
                current_age = dog.get('age_months')
                age_unknown = st.checkbox(
                    'A kutya életkora nem ismert',
                    value=current_age is None,
                    key=f'shelter_edit_age_unknown_{dog_id}'
                )
                age_years = st.number_input(
                    'Becsült életkor (év)',
                    min_value=0, max_value=30, step=1,
                    value=int((current_age or 0) // 12),
                    key=f'shelter_edit_age_years_{dog_id}'
                )
                age_months_extra = st.number_input(
                    'Életkor (további hónapok)',
                    min_value=0, max_value=11, step=1,
                    value=int((current_age or 0) % 12),
                    key=f'shelter_edit_age_months_{dog_id}'
                )
                counties = [
                    'Nincs megadva',
                    'Budapest',
                    'Baranya',
                    'Bács-Kiskun',
                    'Békés',
                    'Borsod-Abaúj-Zemplén',
                    'Csongrád-Csanád',
                    'Fejér',
                    'Győr-Moson-Sopron',
                    'Hajdú-Bihar',
                    'Heves',
                    'Jász-Nagykun-Szolnok',
                    'Komárom-Esztergom',
                    'Nógrád',
                    'Pest',
                    'Somogy',
                    'Szabolcs-Szatmár-Bereg',
                    'Tolna',
                    'Vas',
                    'Veszprém',
                    'Zala'
                ]
                current_county = dog.get('county')
                county = st.selectbox(
                    'Vármegye',
                    counties,
                    index=counties.index(current_county) if current_county in counties else 0,
                    key=f'shelter_edit_county_{dog_id}'
                )
                city = st.text_input(
                    'A kutya tartózkodási helye (település)',
                    value=dog.get('city') or '',
                    max_chars=100,
                    key=f'shelter_edit_city_{dog_id}'
                )
                new_image = st.file_uploader('Új fotó (nem kötelező; a régi megmarad)',
                                             type=['jpg', 'jpeg', 'png'],
                                             key=f'shelter_edit_image_{dog_id}')
                submitted = st.form_submit_button('💾 Módosítások mentése')
            if submitted:
                if not name.strip():
                    st.error('Add meg a kutya nevét!')
                else:
                    try:
                        new_image_data = process_image(new_image)
                        new_city = city.strip() or None
                        new_county = None if county == 'Nincs megadva' else county
                        location_changed = (
                            new_city != dog.get('city')
                            or new_county != dog.get('county')
                        )
                        updated = update_shelter_dog(
                            account_id, dog_id, name.strip(), size,
                            energy, garden, kids, exp, new_image_data,
                            age_months=None if age_unknown else int(age_years * 12 + age_months_extra),
                            city=new_city,
                            county=new_county,
                            latitude=None if location_changed else dog.get('latitude'),
                            longitude=None if location_changed else dog.get('longitude'),
                            update_details=True
                        )
                        if updated:
                            st.success('A kutya adatai frissültek.')
                            st.rerun()
                        else:
                            st.error('A kutya nem található a saját fiókodban, vagy nincs jogosultságod.')
                    except Exception as exc:
                        st.error('A módosítás nem sikerült.')
            st.markdown("**⭐ Kiemelt gazdikereső**")

            if not plus_active:
                st.button(
                    "🔒 Kutya kiemelése",
                    key=f"featured_locked_{dog_id}",
                    disabled=True
                )
                st.caption(
                    "Ez a funkció a Menhely Plusz csomagban érhető el."
                )
            else:
                try:
                    with database_connection() as conn:
                        with conn.cursor() as cursor:
                            cursor.execute("""
                                SELECT is_featured
                                FROM dogs
                                WHERE id = %s
                                AND shelter_account_id = %s
                            """, (dog_id, account_id))
                            result = cursor.fetchone()

                    if result is not None:
                        featured = bool(result[0])

                        if featured:
                            st.success("⭐ Kiemelt kutya")

                        label = (
                            "Kiemelés megszüntetése"
                            if featured
                            else "⭐ Kutya kiemelése"
                        )

                        if st.button(
                            label,
                            key=f"featured_toggle_{dog_id}"
                        ):
                            if set_shelter_dog_featured(
                                account_id, dog_id, not featured
                            ):
                                st.rerun()
                            else:
                                st.warning(
                                    "A kiemelés nem módosítható. "
                                    "Maximum 5 kiemelt kutya engedélyezett, "
                                    "aktív Plusz előfizetéssel."
                                )

                except Exception:
                    st.error("A kiemelés kezelése nem sikerült.")
            confirm = st.checkbox('Biztosan törölni szeretném ezt a kutyát',
                                  key=f'shelter_confirm_delete_{dog_id}')
            if st.button('🗑️ Saját kutya törlése', key=f'shelter_delete_{dog_id}',
                         disabled=not confirm):
                try:
                    if delete_shelter_dog(account_id, dog_id):
                        st.success('A kutya törölve.')
                        st.rerun()
                    else:
                        st.error('A kutya nem törölhető ebből a menhelyi fiókból.')
                except Exception as exc:
                    st.error('A törlés nem sikerült.')


def render_shelter_approvals():
    st.header('🛡️ Menhelyek jóváhagyása')
    # Jóváhagyást kizárólag a tulajdonosi admin végezhet.
    if not st.session_state.get('admin_logged_in', False):
        st.info('A jóváhagyáshoz először jelentkezz be a Tulajdonosi admin fülön.')
        return
    try:
        with database_connection() as conn:
            with conn.cursor() as cursor:
                cursor.execute("""
                    SELECT id, shelter_name, contact_name, email, phone, created_at,
       legal_name, tax_number, registration_number,
       registered_address, billing_address
                    FROM shelter_accounts WHERE status = 'pending'
                    ORDER BY created_at ASC
                """)
                pending = cursor.fetchall()
    except Exception:
        st.error('A jelentkezések lekérése nem sikerült.')
        return
    if not pending:
        st.info('Jelenleg nincs jóváhagyásra váró menhely.')
    for account_id, shelter, contact, email, phone, created, legal_name, tax_number, registration_number, registered_address, billing_address in pending:
        with st.container(border=True):
            st.subheader(shelter)
            st.write(f'Kapcsolattartó: {contact}')
            st.write(f'E-mail: {email}')
            st.write(f'Telefon: {phone or "Nincs megadva"}')
            st.markdown("**Hivatalos szervezeti és számlázási adatok**")
            st.write(f'Hivatalos szervezeti név: {legal_name or "Nincs megadva"}')
            st.write(f'Adószám: {tax_number or "Nincs megadva"}')
            st.write(f'Nyilvántartási szám: {registration_number or "Nincs megadva"}')
            st.write(f'Székhely: {registered_address or "Nincs megadva"}')
            st.write(f'Számlázási cím: {billing_address or "Nincs megadva"}')
            st.caption(f'Jelentkezés: {created:%Y-%m-%d %H:%M}')
            with st.form(key=f'approval_form_{account_id}'):
                decision = st.radio('Döntés', ['Még nem döntöttem', 'Jóváhagyás', 'Elutasítás'], key=f'decision_{account_id}')
                submitted = st.form_submit_button('Döntés mentése')
            if submitted:
                if not st.session_state.get('admin_logged_in', False):
                    st.error('Nincs tulajdonosi jogosultság.')
                    return
                status = {'Jóváhagyás': 'approved', 'Elutasítás': 'rejected'}.get(decision)
                if not status:
                    st.warning('Válassz jóváhagyást vagy elutasítást.')
                else:
                    try:
                        with database_connection() as conn:
                            with conn.cursor() as cursor:
                            
                                cursor.execute("""
                        UPDATE shelter_accounts
                        SET status = %s,
                            plan = CASE
                                WHEN %s = 'approved' AND plus_expires_at IS NULL
                                THEN 'plus'
                                ELSE plan
                            END,
                            plus_expires_at = CASE
                                WHEN %s = 'approved' AND plus_expires_at IS NULL
                                THEN NOW() + INTERVAL '30 days'
                                ELSE plus_expires_at
                            END
                        WHERE id = %s AND status = 'pending'
                    """, (status, status, status, account_id))
                                updated = cursor.rowcount > 0
                        if updated:
                            if status == "approved":
                                send_email(
                                    email,
                                    "Mancspárosító – Jóváhagyott regisztráció",
                                    f"Kedves {contact}!\n\n"
                                    "Örömmel értesítünk, hogy jelentkezésedet jóváhagytuk.\n"
                                    "Mostantól beléphetsz és feltöltheted a gazdikereső kutyáidat.\n\n"
                                    "https://mancsparosito.nexthub.hu/\n\n"
                                    "Üdvözlettel:\n"
                                    "A Mancspárosító csapata"
                                )
                            elif status == "rejected":
                                send_email(
                                    email,
                                    "Mancspárosító – Regisztrációs döntés",
                                    f"Kedves {contact}!\n\n"
                                    "Sajnálattal értesítünk, hogy jelentkezésedet jelenleg nem tudjuk jóváhagyni.\n"
                                    "Kérdés esetén vedd fel velünk a kapcsolatot.\n\n"
                                    "Üdvözlettel:\n"
                                    "A Mancspárosító csapata"
                                )

                        st.rerun()
                    except Exception:
                        st.error('A döntés mentése nem sikerült.')




def render_shelter_plus_admin():
    st.subheader("⭐ Menhely Plusz kezelése")

    if not st.session_state.get("admin_logged_in", False):
        st.warning("Ehhez tulajdonosi bejelentkezés szükséges.")
        return

    try:
        with database_connection() as conn:
            with conn.cursor() as cursor:
                cursor.execute("""
                    SELECT id, shelter_name, email, plan, plus_expires_at,
       plus_requested, plus_requested_at
                    FROM shelter_accounts
                    WHERE status = 'approved'
                    ORDER BY shelter_name
                """)
                shelters = cursor.fetchall()
    except Exception:
        st.error("A menhelyek lekérdezése nem sikerült.")
        return

    if not shelters:
        st.info("Jelenleg nincs jóváhagyott menhely.")
        return

    for account_id, name, email, plan, expires_at, plus_requested, plus_requested_at in shelters:
        with st.container(border=True):
            st.write(f"**{name}**")
            st.caption(f"📧 E-mail: {email}")
            active = (
                plan == "plus"
                and expires_at is not None
                and expires_at > datetime.now(timezone.utc)
            )

            if active:
                st.success(f"Plusz aktív eddig: {expires_at:%Y-%m-%d}")
            else:
                st.info("Ingyenes csomag")
            if plus_requested:
                st.warning("⏳ Plusz igénylés jóváhagyásra vár!")
                if plus_requested_at:
                    st.caption(
                        f"Igénylés dátuma: {plus_requested_at:%Y.%m.%d.}"
                    )
            if st.button(
                "⭐ 30 napos Plusz aktiválása",
                key=f"activate_plus_{account_id}"
            ):
                try:
                    with database_connection() as conn:
                        with conn.cursor() as cursor:
                            cursor.execute("""
                                UPDATE shelter_accounts
                                SET plan = 'plus',
    plus_expires_at =
        NOW() + INTERVAL '30 days',
    plus_requested = FALSE,
    plus_requested_at = NULL
                                WHERE id = %s
                                  AND status = 'approved'
                            """, (account_id,))
                    st.success("A 30 napos Plusz aktiválva!")
                    st.rerun()
                except Exception:
                    st.error("Az aktiválás nem sikerült.")
            if plus_requested:
                if st.button(
                    "❌ Plusz igénylés elutasítása",
                    key=f"reject_plus_{account_id}"
                ):
                    try:
                        with database_connection() as conn:
                            with conn.cursor() as cursor:
                                cursor.execute("""
                                    UPDATE shelter_accounts
                                    SET plus_requested = FALSE,
                                        plus_requested_at = NULL
                                    WHERE id = %s
                                    AND status = 'approved'
                                    AND plus_requested = TRUE
                                """, (account_id,))
                            conn.commit()
                        st.rerun()
                    except Exception:
                        st.error("Az elutasítás nem sikerült.")
def expire_shelter_plus():
    with database_connection() as conn:
        with conn.cursor() as cursor:
            cursor.execute("""
                WITH expired AS (
                    UPDATE shelter_accounts
                    SET plan = 'free'
                    WHERE plan = 'plus'
                      AND plus_expires_at IS NOT NULL
                      AND plus_expires_at <= NOW()
                    RETURNING id
                )
                UPDATE dogs SET is_featured = FALSE
                WHERE is_featured = TRUE
                  AND shelter_account_id IN (SELECT id FROM expired)
            """)

# =====================================================
# 16. FŐPROGRAM
# =====================================================

def main():

    shelter_reset_token = st.query_params.get("reset_shelter")

    if shelter_reset_token:
        st.header("🔑 Új menhelyi jelszó beállítása")
        st.info("Az új jelszó legalább 12 karakter legyen.")

        with st.form("shelter_new_password_form"):
            new_password = st.text_input(
                "Új jelszó",
                type="password",
                max_chars=128
            )

            confirm_password = st.text_input(
                "Új jelszó megerősítése",
                type="password",
                max_chars=128
            )

            submitted = st.form_submit_button(
                "Jelszó mentése"
            )

        if submitted:
            if len(new_password) < 12:
                st.error("A jelszó legalább 12 karakter legyen.")
            elif new_password != confirm_password:
                st.error("A két jelszó nem egyezik.")
            else:
                try:
                    if reset_shelter_password(
                        shelter_reset_token, new_password
                    ):
                        st.session_state.shelter_account_id = None
                        st.success("A jelszó sikeresen megváltozott!")
                    else:
                        st.error("A link érvénytelen vagy lejárt.")
                except Exception:
                    st.error("A jelszó visszaállítása nem sikerült.")

        if st.button("Vissza a belépéshez", key="shelter_reset_back"):
            del st.query_params["reset_shelter"]
            st.rerun()

        return

    reset_token = st.query_params.get("reset_adopter")

    if reset_token:
        st.header("🔑 Új jelszó beállítása")
        st.info("Az új jelszó legalább 12 karakter legyen.")

        with st.form("adopter_new_password_form"):
            new_password = st.text_input(
                "Új jelszó",
                type="password",
                max_chars=128
            )

            confirm_password = st.text_input(
                "Új jelszó megerősítése",
                type="password",
                max_chars=128
            )

            submitted = st.form_submit_button(
                "💾 Új jelszó mentése"
            )

        if submitted:
            if len(new_password) < 12:
                st.warning(
                    "A jelszó legalább 12 karakter legyen."
                )
            elif new_password != confirm_password:
                st.error("A két jelszó nem egyezik.")
            else:
                try:
                    if reset_adopter_password(
                        reset_token, new_password
                    ):
                        st.session_state.pop(
                            "adopter_account", None
                        )
                        st.session_state[
                            "adopter_reset_success"
                        ] = True
                        st.query_params.pop(
                            "reset_adopter", None
                        )
                        st.rerun()
                    else:
                        st.error(
                            "A link érvénytelen vagy lejárt."
                        )
                except Exception:
                    st.error(
                        "Átmeneti rendszerhiba."
                    )

        if st.button("Vissza a főoldalra"):
            st.query_params.pop("reset_adopter", None)
            st.rerun()

        return

    if st.session_state.pop("adopter_reset_success", False):
        st.success(
            "Sikeres jelszóváltoztatás! "
            "Most már beléphetsz az új jelszavaddal."
        )
    token = st.query_params.get("verify_adopter")

    if token:
        try:
            if verify_adopter_email(token):
                st.success("Az e-mail-címed hitelesítése sikeres!")
            else:
                st.error("A hitelesítő link érvénytelen vagy lejárt.")
        except Exception:
            st.error("A hitelesítés átmenetileg nem sikerült.")

        st.query_params.pop("verify_adopter", None)

    if "demo_dogs" not in st.session_state:
            
        st.session_state.demo_dogs = []

    if "admin_logged_in" not in st.session_state:
        st.session_state.admin_logged_in = False

    owner_secret = os.getenv("OWNER_ADMIN_PASSWORD", "")
    owner_fingerprint = hashlib.sha256(owner_secret.encode("utf-8")).hexdigest() if owner_secret else None
    if st.session_state.get("admin_logged_in") and (
        not owner_fingerprint or st.session_state.get("owner_auth_fingerprint") != owner_fingerprint
    ):
        st.session_state.admin_logged_in = False

    if "confirm_delete" not in st.session_state:
        st.session_state.confirm_delete = None

    st.title(
        "🐶 Gazdikereső"
    )

    st.subheader(
        "Találd meg a hozzád legjobban illő négylábú társat!"
    )

    st.write(
        "Segítünk összekötni a gazdijelölteket "
        "a szerető otthonra váró kutyákkal."
    )

    try:

        init_database()

    except Exception as e:

        st.error(
            f"Az adatbázis nem érhető el: {e}"
        )

        st.info(
            "Ellenőrizd a DB_URL beállítását "
            "és az adatbázis elérhetőségét."
        )

        return

    try:
        init_shelter_accounts()
        init_shelter_dog_ownership()
        expire_shelter_plus()
    except Exception:
        st.error("A menhelyi fiókok és a kutyák adatbázisa nem érhető el.")
        return
   
    

    tab1, tab2, tab3, tab4, tab5, tab6, tab7, tab8 = st.tabs([
        "🔍 Kutyakereső",
        "🧪 Demó mód",
        "🔐 Tulajdonosi admin",
        "📝 Menhelyi regisztráció",
        "🔑 Menhelyi belépés",
        "🛡️ Jóváhagyások",
        "🐾 Gazdijelölti regisztráció",
        "🔑 Gazdijelölti belépés"
    ])

    with tab1:

        render_live_search()

    with tab2:

        render_demo_tab()

    with tab3:

        render_admin_tab()

    with tab4:
        render_shelter_registration()

    with tab5:
        render_shelter_login()

    with tab6:
        render_shelter_approvals()
        
        render_shelter_plus_admin()

    with tab7:
        render_adopter_registration()
    with tab8:
        render_adopter_login()
# =====================================================
# 17. PROGRAM INDÍTÁSA
# =====================================================

if __name__ == "__main__":

    main()
