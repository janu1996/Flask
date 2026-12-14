#ADMIN  DASHBOARD
use ecommerece;

show tables;

select * from users;

UPDATE USERS
SET ROLE ='ADMIN'
WHERE EMAIL = 'jahnavisaidevi@gmail.com'
	AND IS_ACTIVE = TRUE
    AND IS_VERIFIED = TRUE;
#CREATE CATEGORIES    
CREATE  TABLE IF NOT EXISTS CATEGORIES(
	NAME VARCHAR(50) PRIMARY KEY
    );
show tables; 
DESC Categories;
#TO include categories from products table into categories table
INSERT IGNORE INTO CATEGORIES(NAME)
SELECT DISTINCT TRIM(CATEGORY)
FROM PRODUCTS
WHERE CATEGORY IS NOT NULL 
	AND TRIM(CATEGORY) <> '';
select * from categories;