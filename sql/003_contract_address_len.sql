-- 003: mở rộng contract_address (một số token Alpha có địa chỉ > 80 ký tự, vd TRUTHUSDT)
ALTER TABLE symbols
  MODIFY COLUMN contract_address VARCHAR(255) NULL;
ALTER TABLE coin_mapping
  MODIFY COLUMN contract_address VARCHAR(255) NULL;
