# Operators change this through the API, so Terraform only seeds it.
resource "aws_dynamodb_table_item" "provisioning_switch" {
  table_name = aws_dynamodb_table.control.name
  hash_key   = aws_dynamodb_table.control.hash_key
  range_key  = aws_dynamodb_table.control.range_key

  item = jsonencode({
    pk      = { S = "CONFIG" }
    sk      = { S = "provisioning" }
    enabled = { BOOL = true }
  })

  lifecycle {
    ignore_changes = [item]
  }
}
