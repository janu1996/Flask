
from database.connection import DatabaseConnection
from hmac import compare_digest

# hmac module is to generate and verify keyed-hash
# message authentication codes.


class AuthQueries:

    @staticmethod
    def insertUserRecord(name, email, phone, password_hash):
        with DatabaseConnection() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    INSERT INTO USERS(
                        USERNAME, EMAIL,
                        PHONE, HASHPASSWORD,
                        ROLE, IS_VERIFIED
                    )
                    VALUES(%s, %s, %s, %s, 'USER', FALSE)
                    """,
                    (name, email, phone, password_hash),
                )

                user_id = cursor.lastrowid

            connection.commit()
            return user_id

    @staticmethod
    def getUserData(email):
        with DatabaseConnection() as connection:
            with connection.cursor(
                dictionary=True,
                buffered=True
            ) as cursor:
                cursor.execute(
                    """
                    SELECT
                        USERID AS userid,
                        USERNAME AS username,
                        EMAIL AS email,
                        HASHPASSWORD AS hashpassword,
                        ROLE AS role,
                        IS_ACTIVE AS is_active,
                        IS_VERIFIED AS is_verified
                    FROM USERS
                    WHERE EMAIL = %s
                    """,
                    (email,),
                )

                return cursor.fetchone()

    @staticmethod
    def saveVerificationCode(user_id, code_hash):
        with DatabaseConnection() as connection:

            # This query generates and stores a new OTP for user
            # while preventing them from requesting new codes
            # too quickly.

            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    UPDATE USERS
                    SET OTP_HASH = %s,
                    OTP_EXPIRES_AT = UTC_TIMESTAMP() +
                    INTERVAL 10 MINUTE,
                    OTP_ATTEMPTS = 0
                    WHERE USERID = %s
                    AND ROLE = 'USER'
                    AND IS_ACTIVE = TRUE
                    AND IS_VERIFIED = FALSE
                    AND (
                        OTP_EXPIRES_AT IS NULL
                        OR OTP_EXPIRES_AT <= UTC_TIMESTAMP() +
                        INTERVAL 9 MINUTE
                    )
                    """,
                    (code_hash, user_id),
                )

                saved = cursor.rowcount == 1
                connection.commit()
                return saved

    @staticmethod
    # Email OTP Verification after Registration
    # Finds an eligible user
    # Locks the user row during verification
    # Compares the hashes
    # Saves the result

    def verifyCode(user_id, code_hash):
        with DatabaseConnection() as connection:
            with connection.cursor(dictionary=True) as cursor:
                cursor.execute(
                    """
                    SELECT OTP_HASH AS otp_hash
                    FROM USERS
                    WHERE USERID = %s
                    AND ROLE = 'USER'
                    AND IS_ACTIVE = TRUE
                    AND IS_VERIFIED = FALSE
                    AND OTP_EXPIRES_AT > UTC_TIMESTAMP()
                    AND OTP_ATTEMPTS < 5
                    FOR UPDATE
                    """,
                    (user_id,),
                )

                pending_user = cursor.fetchone()

                if pending_user is None:
                    return False

                stored_hash = pending_user['otp_hash']

                verified = (
                    stored_hash is not None
                    and compare_digest(stored_hash, code_hash)
                )

                if verified:
                    cursor.execute(
                        """
                        UPDATE USERS
                        SET IS_VERIFIED = TRUE,
                        OTP_HASH = NULL,
                        OTP_EXPIRES_AT = NULL,
                        OTP_ATTEMPTS = 0
                        WHERE USERID = %s
                        """,
                        (user_id,),
                    )

                else:
                    cursor.execute(
                        """
                        UPDATE USERS
                        SET OTP_ATTEMPTS = OTP_ATTEMPTS + 1
                        WHERE USERID = %s
                        """,
                        (user_id,),
                    )

            connection.commit()
            return verified


# Define Active products
def get_active_products():
    with DatabaseConnection() as connection:
        with connection.cursor(dictionary=True) as cursor:
            cursor.execute(
                """
                SELECT
                    PRODUCTID AS id,
                    PRODUCTNAME AS name,
                    DESCRIPTION AS description,
                    CATEGORY AS category,
                    SALEPRICE AS price,
                    COALESCE(QUANTITY, 0) AS quantity,
                    IMGNAME AS image_name,
                    STOREDPATH AS image_path
                FROM PRODUCTS
                WHERE IS_ACTIVE = TRUE
                ORDER BY PRODUCTID DESC
                """
            )

            return cursor.fetchall()


def get_product_categories():
    with DatabaseConnection() as connection:
        with connection.cursor(dictionary=True) as cursor:

            # Fetches unique alphabetical list of non-empty
            # product categories.

            cursor.execute(
                """
                SELECT DISTINCT TRIM(CATEGORY) AS category
                FROM PRODUCTS
                WHERE IS_ACTIVE = TRUE
                AND CATEGORY IS NOT NULL
                AND TRIM(CATEGORY) <> ''
                ORDER BY category
                """
            )

            return cursor.fetchall()
